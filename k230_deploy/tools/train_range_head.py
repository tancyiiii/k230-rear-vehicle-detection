"""Adapt the existing six-class YOLO11 head to native 320px frames on CPU."""
import argparse
import random
from pathlib import Path
from zipfile import ZipFile

import cv2
import numpy as np
import torch
from ultralytics import YOLO
from ultralytics.cfg import get_cfg
from ultralytics.utils.loss import BboxLoss, v8DetectionLoss


ROOT = Path(__file__).resolve().parents[1]


class SizeLoss(BboxLoss):
    """Add relative edge-length error to CIoU, emphasizing scale over translation."""

    def __init__(self, reg_max, height_weight=0.3):
        super().__init__(reg_max)
        self.height_weight = height_weight

    def forward(self, distribution, boxes, anchors, targets, scores, total, mask):
        iou, dfl = super().forward(distribution, boxes, anchors, targets, scores, total, mask)
        pred = boxes[mask]
        truth = targets[mask]
        sizes = (pred[:, 2:] - pred[:, :2]).clamp_min(0.01)
        expected = (truth[:, 2:] - truth[:, :2]).clamp_min(0.01)
        errors = (sizes / expected).log().abs().clamp_max(1)
        weight = scores.sum(-1)[mask]
        h = self.height_weight
        scale_loss = (weight * ((1-h) * errors[:, 0] + h * errors[:, 1])).sum() / total
        return iou + 0.45 * scale_loss, dfl


def samples(archive, split):
    return sorted(n for n in archive.namelist()
                  if f"/train/{split}/images/" in n
                  and n.lower().endswith(".jpg"))


def read_sample(archive, name, size=320):
    image = cv2.imdecode(np.frombuffer(archive.read(name), np.uint8), cv2.IMREAD_COLOR)
    image = cv2.resize(image, (size, size), interpolation=cv2.INTER_LINEAR)
    label = name.replace("/images/", "/labels/")[:-4] + ".txt"
    rows = np.fromstring(archive.read(label).decode("utf-8-sig"), dtype=np.float32, sep=" ")
    return cv2.cvtColor(image, cv2.COLOR_BGR2RGB), rows.reshape(-1, 5)


def train(args):
    torch.set_num_threads(args.threads)
    torch.manual_seed(args.seed)
    cv2.setNumThreads(1)
    rng = random.Random(args.seed)
    yolo = YOLO(str(ROOT / "models/best.pt"))
    model = yolo.model.float().eval().to(memory_format=torch.channels_last)
    model.requires_grad_(False)
    head = model.model[-1]
    head.cv2.requires_grad_(True)
    head.cv3.requires_grad_(True)
    # Keep batch norm statistics frozen, return raw feature maps for the loss.
    head.training = True
    model.args = get_cfg()
    model.args.imgsz = 320
    loss = v8DetectionLoss(model)
    loss.bbox_loss = SizeLoss(head.reg_max)
    optimizer = torch.optim.AdamW([p for p in head.parameters() if p.requires_grad],
                                  lr=args.lr, weight_decay=0.0005)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(args.archive) as archive:
        names = samples(archive, "train")
        if not names:
            raise ValueError("No training images in archive")
        rng.shuffle(names)
        if args.limit:
            names = names[:args.limit]
        total_steps = (len(names) + args.batch - 1) // args.batch
        scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(
            optimizer, total_steps, eta_min=args.lr * 0.1)
        print("train images", len(names), "steps", total_steps, flush=True)
        for step, start in enumerate(range(0, len(names), args.batch), 1):
            images, labels = [], []
            for i, name in enumerate(names[start:start + args.batch]):
                image, rows = read_sample(archive, name)
                if rng.random() < 0.5:
                    image = image[:, ::-1]
                    rows[:, 1] = 1 - rows[:, 1]
                images.append(image)
                labels.append(np.column_stack((np.full(len(rows), i, np.float32), rows)))
            batch = torch.from_numpy(np.concatenate(labels))
            inputs = torch.from_numpy(np.stack(images)).permute(0, 3, 1, 2).float() / 255
            optimizer.zero_grad(set_to_none=True)
            value, items = loss(model(inputs), dict(batch_idx=batch[:, 0], cls=batch[:, 1],
                                                   bboxes=batch[:, 2:]))
            value.sum().backward()
            torch.nn.utils.clip_grad_norm_(head.parameters(), 10, error_if_nonfinite=True)
            optimizer.step()
            scheduler.step()
            if step == 1 or step % 50 == 0 or step == total_steps:
                print(step, "box/cls/dfl", items.tolist(), flush=True)
    model.eval()
    model.to(memory_format=torch.contiguous_format)
    model.args = vars(model.args)
    torch.save({"model": model.half(), "train_args": model.args, "epoch": 0}, args.output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=ROOT.parent / "后方来车.zip")
    parser.add_argument("--output", type=Path, default=ROOT / "models/vehicle_range.pt")
    parser.add_argument("--threads", type=int, default=6)
    parser.add_argument("--seed", type=int, default=230)
    parser.add_argument("--batch", type=int, default=12)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--lr", type=float, default=0.00012)
    train(parser.parse_args())
