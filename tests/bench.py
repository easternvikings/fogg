#!/usr/bin/env python3
"""Time the model on one phrase, a few times over.

    tests/bench.py "turn the volume down"
    tests/bench.py "turn the volume down" reasoning_effort=low max_tokens=200

Nothing is carried out. With Claude as the model, each run starts a fresh
Claude and gives it the head start it has while you speak, so the time shown
is what you wait after releasing the key. With a local server, each
NAME=VALUE is added to the request for that run, on top of [model.openai]
extra, to see what a setting costs before you keep it.
"""

import importlib.machinery
import importlib.util
import json
import os
import sys
import time

here = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
loader = importlib.machinery.SourceFileLoader("fogg", os.path.join(here, "fogg"))
fogg = importlib.util.module_from_spec(importlib.util.spec_from_loader("fogg", loader))
loader.exec_module(fogg)

if len(sys.argv) < 2:
    sys.exit(__doc__.strip())
phrase, settings = sys.argv[1], sys.argv[2:]
cfg = fogg.load_config()
routes = fogg.routes_of(cfg)
window = {"class": "foot", "title": "user@host:~"}


def show(label, attempt, ms, said, facts):
    read_in, wrote = (facts.get("tokens") or [None, None])[:2]
    print(f"{label:28} #{attempt} {ms:5} ms  read {read_in} tokens, wrote {wrote}  {said.strip()[:90]}")


if fogg.provider_of(cfg) == "claude":
    for attempt in (1, 2, 3):
        brain = fogg.ready_brain(cfg, routes, settle=1.5)
        t = time.monotonic()
        try:
            said, facts = brain.ask(fogg.question(phrase, window))
        except Exception as e:
            print(f"Claude                       error: {e}")
            break
        finally:
            ms = int((time.monotonic() - t) * 1000)
            brain.close(wait=True)
        show("Claude, ready", attempt, ms, said, facts)
else:
    runs = [("as configured", {})]
    for s in settings:
        if "=" in s:
            key, value = s.split("=", 1)
            try:
                value = json.loads(value)
            except ValueError:
                pass
            runs.append((s, {key: value}))
    for label, extra in runs:
        for attempt in (1, 2, 3):
            t = time.monotonic()
            try:
                client = fogg.model_client(cfg)
                said, facts = client.route(
                    fogg.instructions(cfg, routes),
                    fogg.question(phrase, window),
                    extra=extra,
                )
            except Exception as e:
                print(f"{label:28} error: {e}")
                break
            show(label, attempt, int((time.monotonic() - t) * 1000), said, facts)
