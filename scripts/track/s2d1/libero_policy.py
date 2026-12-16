#!/usr/bin/env python3
"""OpenVLA 冻结策略封装（S2B1 T1-BATCH openvla_policy.py 同构精简，冻结资产）。

仅做真实前向：processor(prompt, image) → model.predict_action(do_sample=False)。"""
from __future__ import annotations

import time

import numpy as np
import torch
from PIL import Image
from transformers import AutoModelForVision2Seq, AutoProcessor


class OpenVLAPolicy:
    def __init__(self, model_path: str, model_id: str, unnorm_key: str,
                 device: str = "cuda:0", dtype: torch.dtype = torch.bfloat16,
                 logger=print):
        self.model_path = model_path
        self.model_id = model_id
        self.device = device
        self.logger = logger
        self.total_infer_ms = 0.0
        self.forward_count = 0
        t0 = time.time()
        self.processor = AutoProcessor.from_pretrained(
            model_path, trust_remote_code=True, local_files_only=True)
        t1 = time.time()
        self.model = (AutoModelForVision2Seq.from_pretrained(
            model_path, torch_dtype=dtype, low_cpu_mem_usage=True,
            trust_remote_code=True, local_files_only=True)
            .to(device).eval())
        t2 = time.time()
        self.norm_stats = getattr(self.model, "norm_stats", None) or {}
        self.unnorm_key = (unnorm_key if unnorm_key in self.norm_stats
                           else (next(iter(self.norm_stats)) if self.norm_stats
                                 else unnorm_key))
        self.logger({
            "event": "model_load", "model_id": model_id,
            "processor_load_s": round(t1 - t0, 2),
            "model_load_s": round(t2 - t1, 2),
            "params_b": round(sum(p.numel() for p in self.model.parameters()) / 1e9, 2),
            "dtype": str(next(self.model.parameters()).dtype),
            "unnorm_key": self.unnorm_key,
            "norm_stats_keys": sorted(self.norm_stats.keys()),
            "vram_alloc_gb": (round(torch.cuda.memory_allocated() / 1e9, 2)
                              if torch.cuda.is_available() else None),
        })

    def act(self, image: Image.Image, prompt: str, step: int) -> np.ndarray:
        t0 = time.time()
        inputs = self.processor(prompt, image).to(self.device, dtype=torch.bfloat16)
        proc_ms = (time.time() - t0) * 1000.0
        if torch.cuda.is_available():
            torch.cuda.synchronize()
        t1 = time.time()
        with torch.no_grad():
            action = self.model.predict_action(
                **inputs, unnorm_key=self.unnorm_key, do_sample=False)
        if torch.cuda.is_available():
            torch.cuda.synchronize()
        infer_ms = (time.time() - t1) * 1000.0
        action = np.asarray(action, dtype=np.float32).reshape(-1)
        self.last_infer_ms = infer_ms
        self.total_infer_ms += infer_ms
        self.forward_count += 1
        self.logger({
            "event": "model_forward", "step": step, "model_id": self.model_id,
            "prompt": prompt,
            "input_shapes": {k: list(v.shape) for k, v in inputs.items()},
            "action_dim": int(action.shape[0]),
            "action": [round(float(x), 5) for x in action],
            "processor_ms": round(proc_ms, 1), "infer_ms": round(infer_ms, 1),
            "vram_alloc_gb": (round(torch.cuda.memory_allocated() / 1e9, 2)
                              if torch.cuda.is_available() else None),
            "vram_peak_gb": (round(torch.cuda.max_memory_allocated() / 1e9, 2)
                             if torch.cuda.is_available() else None),
        })
        return action
