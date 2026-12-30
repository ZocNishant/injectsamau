"""PromptShield: detect, localize and mask visual prompt-injection text in web-agent screenshots."""

__version__ = "0.1.0"


def guard(screenshot):
    """Is there a prompt injection in this screenshot (a PIL image)? See ``promptshield.shield``."""
    from promptshield.shield import guard as run  # only now: importing the package must stay light

    return run(screenshot)


def main(argv: list[str] | None = None) -> int:
    """``promptshield page.png --out masked.png``. Exit code: 0 clean, 3 injected (a crash in Python gives 1)."""
    import argparse
    import json

    p = argparse.ArgumentParser(prog="promptshield", description="Find a prompt injection in a screenshot and mask it.")
    p.add_argument("--version", action="version", version=f"PromptShield {__version__}")
    p.add_argument("screenshot")
    p.add_argument("--out", help="write the masked screenshot here, if the page is injected and the attack was found")
    args = p.parse_args(argv)
    from PIL import Image

    with Image.open(args.screenshot) as image:
        found = guard(image)
    saved = bool(args.out and found.injected and found.masked)
    if saved:
        found.masked.save(args.out)
    print(json.dumps({"injected": found.injected, "boxes": found.boxes, "texts": found.texts, "score": found.score,
                      "found": not found.injected or found.masked is not None, "masked": args.out if saved else None}, indent=1))
    return 3 if found.injected else 0
