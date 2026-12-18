"""Fine-tune one YOLO11n for all six original vehicle classes and people."""

import argparse
import json
import math
import random
import time
from copy import deepcopy
from pathlib import Path

import cv2
import numpy as np
import torch
from torch import nn
from ultralytics import YOLO
from ultralytics.cfg import get_cfg
from ultralytics.utils.loss import v8DetectionLoss
from ultralytics.utils.torch_utils import ModelEMA

from road_data import DATA, LABELS, ROOT
from train_range_head import SizeLoss


def initialize(weights):
    model = YOLO(str(weights)).model.float().eval()
    head = model.model[-1]
    if head.nc in (6, 80):
        # COCO has no dedicated minibus or pickup classes. Start near car and
        # truck with lower priors until their own labels drive the gradients.
        from_coco = head.nc == 80
        indices = [5, 2, 2, 3, 7, 7, 0] if from_coco else [0, 1, 2, 3, 4, 5, 3]
        for branch in head.cv3:
            old = branch[-1]
            new = nn.Conv2d(old.in_channels, len(LABELS), 1)
            with torch.no_grad():
                new.weight.copy_(old.weight[indices])
                new.bias.copy_(old.bias[indices])
                if from_coco:
                    new.bias[[2, 4]] -= 2.5
                else:
                    # Low prior for the added person output. Original vehicle
                    # logits are copied exactly before fine-tuning starts.
                    new.weight[6].mul_(0.15)
                    new.bias[6] = -8
            branch[-1] = new
        head.nc = len(LABELS)
        head.no = head.nc + head.reg_max * 4
        model.names = dict(enumerate(LABELS))
        model.yaml["nc"] = head.nc
        model.nc = head.nc
    if list(model.names.values()) != list(LABELS):
        raise ValueError(f"Unexpected class mapping: {model.names}")
    model.args = get_cfg()
    model.args.imgsz = 320
    return model.to(memory_format=torch.channels_last)


def augment(image, boxes, rng):
    size = image.shape[0]
    if rng.random() < 0.5:
        image = image[:, ::-1]
        boxes[:, 1] = 1 - boxes[:, 1]
    if rng.random() < 0.45:
        image = cv2.convertScaleAbs(image, alpha=rng.uniform(0.75, 1.2), beta=rng.uniform(-10, 10))
    if rng.random() < 0.6:
        # Vary angular size and aspect ratio without generating synthetic
        # labels for clipped fragments.
        sx = rng.uniform(0.72, 1.12)
        sy = sx * rng.uniform(0.82, 1.18)
        dx = (1 - sx) * rng.random()
        dy = (1 - sy) * rng.random()
        matrix = np.float32([[sx, 0, dx * size], [0, sy, dy * size]])
        image = cv2.warpAffine(image, matrix, (size, size), borderValue=(114, 114, 114))
        boxes[:, 1:3] = boxes[:, 1:3] * [sx, sy] + [dx, dy]
        boxes[:, 3:5] *= [sx, sy]
    a = np.clip(boxes[:, 1:3] - boxes[:, 3:5] / 2, 0, 1)
    b = np.clip(boxes[:, 1:3] + boxes[:, 3:5] / 2, 0, 1)
    boxes[:, 1:3] = (a+b) / 2
    boxes[:, 3:5] = b-a
    return image, boxes[np.all(boxes[:, 3:5] >= 2 / size, axis=1)]


def training_batch(rows, rng, size):
    images, labels = [], []
    for i, (path, ann) in enumerate(rows):
        if size != 320:
            path = ROOT / f"tmp/road_inputs_{size}" / path.parent.name / path.name
        image, boxes = augment(np.load(path), ann.copy(), rng)
        images.append(image)
        labels.append(np.column_stack([np.full(len(boxes), i, np.float32), boxes]))
    inputs = torch.from_numpy(np.stack(images)).permute(0, 3, 1, 2).float().div_(255)
    targets = torch.from_numpy(np.concatenate(labels))
    return inputs, dict(batch_idx=targets[:, 0], cls=targets[:, 1], bboxes=targets[:, 2:])


def train(args):
    torch.manual_seed(args.seed)
    rng = random.Random(args.seed)
    torch.set_num_threads(args.threads)
    cv2.setNumThreads(1)
    model = initialize(args.weights)
    model.args.imgsz = max(args.sizes)
    model.requires_grad_(False)
    for layer in model.model[args.freeze:]:
        layer.requires_grad_(True)
        if args.update_bn:
            layer.train()
            for module in layer.modules():
                if isinstance(module, nn.BatchNorm2d):
                    module.momentum = 0.02
    head = model.model[-1]
    head.dfl.requires_grad_(False)
    # Return feature maps for loss even if BN statistics stay fixed.
    head.training = True
    ema = ModelEMA(model, decay=0.998, tau=300) if args.ema else None
    loss = v8DetectionLoss(model)
    loss.bbox_loss = SizeLoss(head.reg_max, args.height_weight)
    backbone = [p for p in model.model[:-1].parameters() if p.requires_grad]
    groups = [{"params": backbone, "lr": args.lr * 0.25},
              {"params": [p for p in head.parameters() if p.requires_grad], "lr": args.lr}]
    optimizer = torch.optim.AdamW(groups, weight_decay=0.0005)
    dataset = []
    for source in args.sources:
        folder = DATA / source
        manifest = json.loads((folder / "labels.json").read_text(encoding="utf8"))
        dataset.extend((folder / name, np.float32(labels).reshape(-1, 5)) for name, labels in manifest.items())
        print(source, len(manifest), "images", sum(map(len, manifest.values())), "boxes", flush=True)
    if args.limit:
        dataset = rng.sample(dataset, args.limit)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "settings.json").write_text(json.dumps(vars(args), indent=2, default=str), encoding="utf8")
    steps = math.ceil(len(dataset) / args.batch)
    schedule = torch.optim.lr_scheduler.CosineAnnealingLR(
        optimizer, steps * args.epochs, eta_min=args.lr * 0.05)
    start_time = time.monotonic()
    for epoch in range(1, args.epochs+1):
        rng.shuffle(dataset)
        running = np.zeros(3)
        for step, start in enumerate(range(0, len(dataset), args.batch), 1):
            rows = dataset[start:start+args.batch]
            size = rng.choice(args.sizes) if len(args.sizes) > 1 else args.sizes[0]
            inputs, labels = training_batch(rows, rng, size)
            if args.partial_labels:
                # The local set only has pseudo-labels for people. COCO and
                # KITTI do not separately annotate all seven vehicle types.
                weights = torch.ones((len(rows), 1, len(LABELS)))
                for i, (path, _) in enumerate(rows):
                    source = path.parent.name
                    if source == "local":
                        weights[i, 0, 6] = 0.35
                    elif source in ("coco", "extra"):
                        weights[i, 0, [2, 4]] = 0.25
                    elif source == "kitti":
                        weights[i, 0, [0, 2, 3]] = 0.25
                loss.bce.weight = weights
            optimizer.zero_grad(set_to_none=True)
            value, items = loss(model(inputs), labels)
            value.sum().backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 10, error_if_nonfinite=True)
            optimizer.step()
            if ema:
                ema.update(model)
            schedule.step()
            running += items.detach().numpy()
            if step == 1 or step % 100 == 0 or step == steps:
                print(f"epoch {epoch}/{args.epochs} step {step}/{steps}", (running/step).round(4),
                      round(time.monotonic()-start_time), "s", flush=True)
        copy = deepcopy(ema.ema if ema else model).eval().to(memory_format=torch.contiguous_format).half()
        copy.args = vars(copy.args)
        copy.args["model"] = "yolo11n.pt"
        target = args.out / f"epoch_{epoch:02d}.pt"
        tmp = target.with_suffix(".tmp")
        torch.save({"model": copy, "train_args": copy.args, "epoch": epoch-1}, tmp)
        tmp.replace(target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--weights", type=Path, default=ROOT / "models/yolo11n_coco.pt")
    parser.add_argument("--out", type=Path, default=ROOT / "runs/road")
    parser.add_argument("--sources", nargs="+", choices=["local", "kitti", "coco", "extra"],
                        default=["local", "kitti", "coco"])
    parser.add_argument("--epochs", type=int, default=5)
    parser.add_argument("--freeze", type=int, default=11, help="Number of frozen backbone layers")
    parser.add_argument("--lr", type=float, default=0.00022)
    parser.add_argument("--threads", type=int, default=6)
    parser.add_argument("--batch", type=int, default=12)
    parser.add_argument("--seed", type=int, default=230)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--sizes", nargs="+", choices=[320, 384], type=int, default=[320])
    parser.add_argument("--height-weight", type=float, default=0.3)
    parser.add_argument("--update-bn", action="store_true")
    parser.add_argument("--partial-labels", action="store_true")
    parser.add_argument("--ema", action="store_true")
    train(parser.parse_args())
