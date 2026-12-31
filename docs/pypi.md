# InjectSamau

**Find prompt injections in a screenshot, and mask them, before an AI agent sees the page.**

**This is an early research tool, do not rely on it to protect a real agent.** It caught 265 of 266 benchmark attacks that we looked at
while building it, but only 3 of 5 attacks that the author wrote, and it flagged 1 of 5 harmless pages.
[Results and known limits](https://github.com/ZocNishant/injectsamau#results).

```bash
pip install "injectsamau[guard]"
```

```python
from PIL import Image
from injectsamau import guard

found = guard(Image.open("page.png"))
found.injected  # True or False
found.boxes     # what was masked; in the worst case, all text
found.masked    # the screenshot with it covered; None if it was not located: then do not use the page
```

Or `injectsamau page.png --out masked.png` (exit code 0: clean, 3: injected).

Python 3.11 or newer. The first call downloads WARD (1.7 GB). Detection comes from [WARD 0.8B](https://huggingface.co/tricao1105/WARD-0.8b),
an open model by [other researchers](https://arxiv.org/abs/2605.15030). The boxes, the masking and the check of the masked page are ours.

InjectSamau is Nepali for "catch the injection". Code: [github.com/ZocNishant/injectsamau](https://github.com/ZocNishant/injectsamau) (MIT).
