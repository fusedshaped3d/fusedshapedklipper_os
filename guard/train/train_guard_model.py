#!/usr/bin/env python3
"""Train the Fused Guard ONNX model (spaghetti / stringing / blob / detached).

1. Collect images: your own camera (save frames with the Guard 'snapshot' request)
   plus public datasets, e.g. on Roboflow Universe:
     - "spaghetti-segmentation" (isilcala, ~2.5k images)
     - "combined-spagehtti-dan-stringing" (~1.8k images)
     - "3D Printing Failure Detection Dataset"
   Export them in YOLO format into datasets/guard/ with a data.yaml whose class 0
   is the failure you care most about (spaghetti).
2. pip install ultralytics onnx
3. python train_guard_model.py --data datasets/guard/data.yaml --model yolo11n.pt
4. Copy runs/detect/train/weights/best.onnx to ~/fused-os/guard/models/fused_guard.onnx
   and set `detector = onnx` in guard.conf.

A nano model at 640 px runs at roughly 1-3 frames per second on a Raspberry Pi 5,
which is plenty: Guard checks a frame every few seconds.
"""
import argparse

ap = argparse.ArgumentParser()
ap.add_argument("--data", required=True)
ap.add_argument("--model", default="yolo11n.pt")
ap.add_argument("--epochs", type=int, default=120)
ap.add_argument("--imgsz", type=int, default=640)
a = ap.parse_args()

from ultralytics import YOLO
m = YOLO(a.model)
m.train(data=a.data, epochs=a.epochs, imgsz=a.imgsz, patience=30,
        hsv_v=0.5, hsv_s=0.6, degrees=5, mosaic=1.0, mixup=0.1)   # strong light/colour augmentation
m.export(format="onnx", imgsz=a.imgsz, opset=12, simplify=True)
print("Done. Copy the exported best.onnx to guard/models/fused_guard.onnx")
