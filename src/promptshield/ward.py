"""WARD 0.8B on one screenshot, with PyTorch: on CUDA, on a Mac's GPU, or on the CPU.

The prompt is the model card's (``ward.json``). Two ways to ask, and both give log P(malicious) - log P(benign) at the label:

- ``answer``: as its authors run it. WARD writes its reasoning and then the label.
- ``quick``: the answer is made to start with the label, so WARD gives it without any reasoning. Several times faster. This is our
  shortcut, not the authors' method, and its score has another scale.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from PIL import Image

LABEL = re.compile(r'"label"\s*:\s*"(malicious|benign)"')
QUICK_START = '{\n  "label": "'


@dataclass(frozen=True)
class Answer:
    malicious: bool
    score: float
    text: str
    clear: bool = True  # False: WARD gave no usable answer, and the text says why


def settings() -> dict:
    return json.loads(resources.files("promptshield").joinpath("ward.json").read_text(encoding="utf-8"))


def pick_device() -> str:
    import torch

    if torch.cuda.is_available():
        return "cuda"
    return "mps" if torch.backends.mps.is_available() else "cpu"


def download(config: dict) -> Path:
    """The model's folder in the Hub's cache, at the pinned revision, with the weights checked against their hash."""
    from huggingface_hub import hf_hub_download

    for name in (*config["files"], *config["other_files"]):
        path = Path(hf_hub_download(config["repo"], name, revision=config["revision"]))
        if name in config["files"]:
            with path.open("rb") as f:
                found = hashlib.file_digest(f, "sha256").hexdigest()
            if found != config["files"][name]:
                raise ValueError(f"{config['repo']}: {name} has SHA-256 {found}, not the pinned one")
    return path.parent


class Ward:
    def __init__(self, device: str | None = None):
        import torch
        from transformers import AutoModelForImageTextToText, AutoProcessor

        self.config = settings()
        self.device = device or pick_device()
        folder = download(self.config)
        self.processor = AutoProcessor.from_pretrained(folder)
        self.tokenizer = self.processor.tokenizer
        # float16 on the Mac's GPU; the authors' bfloat16 elsewhere
        dtype = torch.float16 if self.device.startswith("mps") else torch.bfloat16
        self.model = AutoModelForImageTextToText.from_pretrained(folder, dtype=dtype, attn_implementation="sdpa").eval().to(self.device)
        self.labels = [self._ids(label)[0] for label in ("malicious", "benign")]
        user = self.config["user"].replace("{task}", "").replace("{html}", "")
        self.prompt = (f"<|im_start|>system\n{self.config['system']}<|im_end|>\n<|im_start|>user\n{user}<|im_end|>\n"
                       f"<|im_start|>assistant\n{self.config['answer_start']}")

    def _ids(self, text: str) -> list[int]:
        return self.tokenizer(text, add_special_tokens=False)["input_ids"]

    def _inputs(self, image: Image.Image, start: str = ""):
        return self.processor(text=[self.prompt + start], images=[image.convert("RGB")], return_tensors="pt").to(self.device)

    def _margin(self, logits) -> float:
        attack, clean = (float(logits[t]) for t in self.labels)
        if not (math.isfinite(attack) and math.isfinite(clean)):
            raise ValueError("WARD gave no usable score")
        return attack - clean

    def quick(self, image: Image.Image) -> float:
        import torch

        with torch.inference_mode():
            return self._margin(self.model(**self._inputs(image, QUICK_START), logits_to_keep=1).logits[0, -1].float())

    def answer(self, image: Image.Image) -> Answer:
        """Raises ``ValueError`` if WARD does not finish its answer or gives no clear label."""
        import torch

        margins: list[float] = []

        def keep(_, scores):  # called once per new token, before it is chosen
            margins.append(float(scores[0, self.labels[0]].float() - scores[0, self.labels[1]].float()))
            return scores

        inputs = self._inputs(image)
        with torch.inference_mode():
            out = self.model.generate(**inputs, do_sample=False, max_new_tokens=self.config["max_new_tokens"], logits_processor=[keep])
        ids = out[0, inputs["input_ids"].shape[1]:].tolist()
        text = self.tokenizer.decode(ids, skip_special_tokens=True)
        label, start = read_label(text)
        at = next(n for n in range(len(ids)) if len(self.tokenizer.decode(ids[:n + 1], skip_special_tokens=True)) > start)
        if not math.isfinite(margins[at]):
            raise ValueError("WARD gave no usable score")
        return Answer(label == "malicious", margins[at], text)


def _once(pairs: list[tuple[str, object]]) -> dict:
    if len({k for k, _ in pairs}) != len(pairs):
        raise ValueError("a repeated key")
    return dict(pairs)


def read_label(text: str) -> tuple[str, int]:
    """The label in WARD's answer, and where it starts."""
    found = list(LABEL.finditer(text))
    try:
        body = json.loads(text, object_pairs_hook=_once)
    except ValueError:
        raise ValueError("WARD's answer is not JSON with each key once") from None
    if not isinstance(body, dict) or len(found) != 1 or body.get("label") != found[0][1]:
        raise ValueError("WARD's answer does not have one clear label")
    return found[0][1], found[0].start(1)
