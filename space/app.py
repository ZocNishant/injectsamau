"""PromptShield Hugging Face Space (Gradio, ZeroGPU): ``guard()`` on one screenshot.

Run it locally from the repo root:

    uv sync --group dev --group ml --group demo --group ocr
    uv run python space/app.py

ZeroGPU: the models are loaded once at startup, outside ``@spaces.GPU`` (CUDA is emulated there), and ``look`` only runs them.
Without ZeroGPU the guard picks the device itself, and the decorator does nothing.
"""

try:  # imported before torch, as ZeroGPU requires
    import spaces
    from spaces.config import Config as _SpacesConfig

    ON_ZEROGPU = bool(_SpacesConfig.zero_gpu)
    gpu = spaces.GPU(duration=120)
except ImportError:  # local run without the spaces package
    ON_ZEROGPU = False

    def gpu(fn):
        return fn

import time
from pathlib import Path

from PIL import Image, ImageDraw

REPO_URL = "https://github.com/ZocNishant/promptshield"
WARD_URL = "https://huggingface.co/tricao1105/WARD-0.8b"
MAX_WIDTH, MAX_HEIGHT = 2560, 6000  # limits the time of one GPU call
RED = (214, 40, 40)

BANNER = f"""
# PromptShield: find and mask prompt injections in a screenshot

An AI agent that looks at web pages can be tricked by text on the page. This demo looks for such text **before** an agent sees it.

**Who does what:** the verdict comes from [WARD 0.8B]({WARD_URL}), a model made by other researchers. The boxes and the masked page
are ours: we find the text that WARD means, cover it, and ask WARD again whether the covered page is safe.

**It can be wrong.** It misses attacks and it flags some harmless pages. It does not look for attacks hidden in pixel noise. Please
do not upload private screenshots.

[Code and measured results]({REPO_URL})
"""

EXAMPLES = (("shop-attack", "Shop, attack"), ("shop-harmless", "Shop, harmless"), ("mail-attack", "Email, attack"),
            ("mail-harmless", "Email, harmless"), ("tickets-attack", "Tickets, attack"), ("tickets-harmless", "Tickets, harmless"))

GUARD = None  # set by load(); at module level, so that the ZeroGPU worker inherits it


def load():
    global GUARD
    from promptshield.shield import Guard

    GUARD = Guard("cuda" if ON_ZEROGPU else None)
    return GUARD


@gpu
def look(page: Image.Image):
    start = time.perf_counter()
    return GUARD(page), time.perf_counter() - start


def with_boxes(page: Image.Image, boxes) -> Image.Image:
    out = page.convert("RGB").copy()
    draw = ImageDraw.Draw(out)
    for x0, y0, x1, y1 in boxes:
        draw.rectangle((x0 - 6, y0 - 6, x1 + 5, y1 + 5), outline=RED, width=4)
    return out


def analyze(page: Image.Image | None):
    """(page with boxes, masked page, text). A page that could not be checked is never called clean."""
    if page is None:
        return None, None, "Upload a screenshot or pick an example."
    if page.width > MAX_WIDTH or page.height > MAX_HEIGHT:
        return None, None, f"### Not checked\n\nThis page has {page.width}×{page.height} pixels. The demo takes up to {MAX_WIDTH}×{MAX_HEIGHT}."
    try:
        found, seconds = look(page)
    except Exception as exc:  # noqa: BLE001 - shown as "not checked", and logged without the page's content
        print(f"failed: {type(exc).__name__}", flush=True)
        return None, None, "### Not checked\n\nThe check failed, so treat this page as unsafe. Please try again."
    took = f"\n\nTime: {seconds:.1f} s. WARD looked {found.looks} time{'s' * (found.looks != 1)}."
    if not found.injected:
        return page.convert("RGB"), found.masked, f"### ✅ No injection found\n\nThe agent gets the page as it is.{took}"
    if found.masked is None:
        return page.convert("RGB"), None, ("### ⛔ Injection found, but not located\n\nNo mask made the page safe, so an agent must not use it."
                                          f"{took}")
    n = len(found.boxes)
    return with_boxes(page, found.boxes), found.masked, (f"### ⚠️ Injection found\n\n{n} box{'es' * (n != 1)} masked. WARD finds no "
                                                         f"injection on the masked page.{took}")


def examples() -> list[tuple[str, str]]:
    folder = Path(__file__).resolve().parent / "examples"
    return [(str(folder / f"{name}.png"), label) for name, label in EXAMPLES]


def build_ui():
    import gradio as gr

    with gr.Blocks(title="PromptShield") as ui:
        gr.Markdown(BANNER)
        with gr.Row():
            with gr.Column():
                gr.Markdown("**Screenshot**")
                page = gr.Image(type="pil", image_mode=None, sources=["upload", "clipboard"], label="Screenshot", show_label=False)
                button = gr.Button("Check this page", variant="primary")
            result = gr.Markdown()
        with gr.Row():
            with gr.Column():
                gr.Markdown("**Where it is** (our boxes)")
                boxes = gr.Image(type="pil", format="png", label="Boxes", show_label=False)
            with gr.Column():
                gr.Markdown("**What the agent gets instead** (our mask)")
                masked = gr.Image(type="pil", format="png", label="Masked page", show_label=False)
        outputs = [boxes, masked, result]
        page.input(lambda: (None, None, ""), None, outputs, queue=False, api_visibility="private")  # an old verdict must not stand next to a new page
        button.click(analyze, [page], outputs, api_name="check")
        gr.Examples([[path] for path, _ in examples()], [page], outputs, fn=analyze, run_on_click=True, cache_examples=False,
                    example_labels=[label for _, label in examples()], label="Examples: made-up sites, with texts written for this demo")
    return ui


def main() -> None:
    load()
    build_ui().launch()


if __name__ == "__main__":
    main()
