"""Every GitHub action the workflows use is a release that runs on Node 24, since Node 20 is deprecated on runners."""
import pathlib
import re

WF = pathlib.Path(__file__).parent / ".github" / "workflows"
NODE24 = {  # the first major of each action that targets Node 24
    "actions/checkout": 5, "actions/setup-python": 6, "actions/upload-artifact": 6, "actions/download-artifact": 7,
    "actions/cache/restore": 5, "actions/cache/save": 5, "actions/cache": 5, "actions/upload-pages-artifact": 5,
    "actions/deploy-pages": 5,
}


def test_every_action_targets_node24():
    old = []
    for f in sorted(WF.glob("*.yml")):
        for name, major in re.findall(r"uses:\s*([\w./-]+)@v(\d+)", f.read_text()):
            if name in NODE24 and int(major) < NODE24[name]:
                old.append(f"{f.name}: {name}@v{major}")
    assert not old, old
