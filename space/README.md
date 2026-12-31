---
title: PromptShield demo
emoji: 🛡️
colorFrom: red
colorTo: gray
sdk: gradio
sdk_version: 6.33.0
python_version: "3.12"
app_file: app.py
pinned: false
license: mit
short_description: "Find and mask prompt injections in a screenshot"
models:
- tricao1105/WARD-0.8b
---

# PromptShield demo

Upload a screenshot of a web page, or pick one of six example pages of made-up sites. The app says whether the page holds a prompt
injection, draws a box around it, and shows the page with the injection masked.

- **Detection comes from [WARD 0.8B](https://huggingface.co/tricao1105/WARD-0.8b)** (Apache-2.0), a model made by other researchers.
- **The boxes and the masking are ours:** OCR reads the page, the text that WARD's answer describes is masked, and WARD checks the
  masked page.
- **It can be wrong:** it misses attacks and flags some harmless pages. Attacks in pixel noise are out of scope.
- **Code and measured results:** [github.com/ZocNishant/promptshield](https://github.com/ZocNishant/promptshield) (this app is `space/app.py`).

The earlier version of this Space showed the ResNet-50 of the v1.0 paper. Its
[model](https://huggingface.co/zocnishant/promptshield-resnet50), [dataset](https://huggingface.co/datasets/zocnishant/promptshield-v1) and
[paper](https://github.com/ZocNishant/promptshield/releases/download/v1.0/promptshield_paper_final.pdf) stay online.
