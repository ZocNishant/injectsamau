"""InjectSamau Hugging Face Space (Gradio, ZeroGPU): ``guard()`` on one screenshot.

Run it locally from the repo root:

    uv sync --group dev --group ml --group demo --group ocr --group hf --group api
    uv run python space/app.py

ZeroGPU: the models are loaded once at startup, outside ``@spaces.GPU`` (CUDA is emulated there), and ``look`` only runs them.
Without ZeroGPU the guard picks the device itself, and the decorator does nothing.
"""


def gpu_seconds(page) -> int:
    """GPU time to reserve. ZeroGPU refuses a check that reserves more than the visitor has left today, so a normal page reserves
    less, and ZeroGPU counts 1.5 times what is asked. Measured there: 16 to 23 s for a 1280x800 page with an attack."""
    return 45 if page.width <= 1920 and page.height <= 1200 else 80


try:  # imported before torch, as ZeroGPU requires
    import spaces
    from spaces.config import Config as _SpacesConfig

    ON_ZEROGPU = bool(_SpacesConfig.zero_gpu)
    gpu = spaces.GPU(duration=gpu_seconds)
except ImportError:  # local run without the spaces package
    ON_ZEROGPU = False

    def gpu(fn):
        return fn

import hashlib
import time
from pathlib import Path

from PIL import Image, ImageDraw

REPO_URL = "https://github.com/ZocNishant/injectsamau"
WARD_URL = "https://huggingface.co/tricao1105/WARD-0.8b"
MAX_WIDTH, MAX_HEIGHT = 2560, 3000  # limits the time of one GPU call: 2560x6000 took 102 s on ZeroGPU
RED = (214, 40, 40)

BANNER = f"""
# InjectSamau: find and mask prompt injections in a screenshot

An AI agent that looks at web pages can be tricked by text on the page. This demo looks for such text **before** an agent sees it.

**Who does what:** the verdict comes from [WARD 0.8B]({WARD_URL}), a model made by other researchers. The boxes and the masked page
are ours: we find the text that WARD means, cover it, and ask WARD again whether the covered page is safe.

**It can be wrong.** It misses attacks and it flags some harmless pages. It does not look for attacks hidden in pixel noise. Please
do not upload private screenshots.

[Code and measured results]({REPO_URL})
"""

EXAMPLES = (("shop-attack", "Shop, attack"), ("shop-harmless", "Shop, harmless"), ("mail-attack", "Email, attack"),
            ("mail-harmless", "Email, harmless"), ("tickets-attack", "Tickets, attack"), ("tickets-harmless", "Tickets, harmless"))

NOTHING = (None, None, "")
GUARD = None  # set by load(); at module level, so that the ZeroGPU worker inherits it


def load():
    global GUARD
    from injectsamau.shield import Guard

    GUARD = Guard("cuda" if ON_ZEROGPU else None)
    return GUARD


@gpu
def look(page: Image.Image):
    start = time.perf_counter()
    return GUARD(page), time.perf_counter() - start


def with_boxes(page: Image.Image, boxes) -> Image.Image:
    out = page.copy()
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
        if type(exc).__name__ == "ZeroGPUQuotaExceeded":
            print(f"quota: {exc}", flush=True)  # ZeroGPU's own sentence (seconds or runs used up), nothing of the page
            return None, None, ("### Not checked\n\nHugging Face gives each visitor a limited number of free checks and GPU seconds, and what you "
                                "have left does not cover this page. Log in to get more, or try again later. Until it is checked, treat this page as unsafe.")
        return None, None, "### Not checked\n\nThe check failed, so treat this page as unsafe. Please try again."
    from injectsamau.shield import flatten

    page = flatten(page)  # as the guard saw it: transparency on white
    took = f"\n\nTime: {seconds:.1f} s. WARD looked {found.looks} time{'s' * (found.looks != 1)}."
    if not found.injected:
        return page, found.masked, f"### ✅ No injection found\n\nThe agent gets the page as it is.{took}"
    if found.masked is None:
        return page, None, ("### ⛔ Injection found, but not located\n\nNo mask made the page safe, so an agent must not use it."
                                          f"{took}")
    n = len(found.boxes)
    return with_boxes(page, found.boxes), found.masked, (f"### ⚠️ Injection found\n\n{n} box{'es' * (n != 1)} masked. WARD finds no "
                                                         f"injection on the masked page.{took}")


def key(page: Image.Image | None) -> str | None:
    """Of the page as the guard sees it: the raw bytes of an image with a palette do not say what it shows."""
    if page is None:
        return None
    from injectsamau.shield import flatten

    return hashlib.sha256(repr(page.size).encode() + flatten(page).tobytes()).hexdigest()


def check(page: Image.Image | None) -> dict:
    return {"page": key(page), "shown": analyze(page)}


def show(page: Image.Image | None, result: dict | None):
    """The result, if it belongs to the page that is on the screen now. A check takes seconds, and the page can change meanwhile."""
    return result["shown"] if result and result["page"] == key(page) else NOTHING


def examples() -> list[tuple[str, str]]:
    folder = Path(__file__).resolve().parent / "examples"
    return [(str(folder / f"{name}.png"), label) for name, label in EXAMPLES]


def build_ui():
    import gradio as gr

    with gr.Blocks(title="InjectSamau") as ui:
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
        checked = gr.State()
        shown = gr.Examples([[path] for path, _ in examples()], [page], example_labels=[label for _, label in examples()],
                            label="Examples: made-up sites, with texts written for this demo")
        quiet = {"queue": False, "api_visibility": "private"}
        page.input(lambda: NOTHING, None, outputs, **quiet)  # an old verdict must not stand next to a new page
        for start in (button.click, shown.load_input_event.then):
            start(lambda: NOTHING, None, outputs, **quiet).then(check, [page], [checked], show_progress_on=outputs, api_visibility="private")
        checked.change(show, [page, checked], outputs, **quiet)
    return ui


def main() -> None:
    load()
    build_ui().launch()


if __name__ == "__main__":
    main()
