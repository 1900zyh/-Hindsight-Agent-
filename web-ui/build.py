"""Build the local Hindsight UI. Run with --dry-run to preview changes."""

import argparse
import hashlib
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

from folders import render_js


ROOT = Path(__file__).resolve().parent
PACKAGE = ROOT / "node_modules/@vectorize-io/hindsight-control-plane"
NEXT = PACKAGE / "standalone/.next"
CHUNKS = NEXT / "static/chunks"
SOURCE = CHUNKS / "09wjwg644oqrb.css"
STATE = ROOT / "build.json"
PICKER = "3h9dp9ds9c11w.js"
UPSTREAM = b"https://github.com/vectorize-io/hindsight"
REPOSITORY = b"https://github.com/1900zyh/-Hindsight-Agent-"
HEADER_CHUNKS = (
    "hindsight-control-plane_src_1ed4vkstwf-qu._.js",
    "hindsight-control-plane_src_20j66h6eta302._.js",
)

# Number of files referring to each original asset in the pinned 1.4.1 package.
# Include the RSC segments and the manifests used on direct bank-page loads.
EXPECTED = {
    SOURCE.name: {".html": 32, ".rsc": 124, ".js": 7},
    "2104qeq0wn4el.js": {".html": 10, ".rsc": 30, ".js": 1},
    PICKER: {".html": 20, ".rsc": 60, ".js": 4},
}


def repository_link(content, *, html=False):
    # Match only header anchors. Documentation links and other URLs stay intact.
    template = (b'<a href="%s" target="_blank" rel="noopener noreferrer"' if html else
                b'"a",{href:"%s",target:"_blank",rel:"noopener noreferrer"')
    old, new = template % UPSTREAM, template % REPOSITORY
    expected = 1 if html else 3  # Static HTML or menu, desktop and loading branches.
    if (content.count(old), content.count(new)) not in ((expected, 0), (0, expected)):
        raise ValueError("Unexpected GitHub header links in Hindsight 1.4.1")
    return content.replace(old, new)


def save(path, content):
    # Keep each file intact if the build is interrupted during a write.
    if not path.resolve().is_relative_to(ROOT):
        raise ValueError(f"Expected a local file: {path}")
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        stream.write(content)
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def prepare_asset(source, prefix, body):
    content = prefix + body
    digest = hashlib.sha256(content).hexdigest()
    # Next caches each asset URL for one year. RSC records require equal byte lengths.
    target = CHUNKS / (digest[:len(source.stem)] + source.suffix)
    if target == source or (target.exists() and target.read_bytes() != content):
        raise ValueError(f"Unexpected file at {target}")

    # Identify past builds by their contents, even if build.json was lost.
    names = {source.name, target.name}
    for path in CHUNKS.glob("*" + source.suffix):
        if len(path.name) == len(source.name) and path.is_file():
            with path.open("rb") as stream:
                if stream.read(len(prefix)) == prefix:
                    names.add(path.name)
    return target, content, digest, names


def plan_updates(assets):
    replacements = {}
    counts = {name: dict.fromkeys(EXPECTED[name], 0) for name in assets}
    for target, _, _, names in assets.values():
        # Some JS references contain only the filename, without static/chunks/.
        for name in names:
            old, new = name.encode("ascii"), target.name.encode("ascii")
            if replacements.setdefault(old, new) != new:
                raise ValueError(f"Conflicting asset reference: {name}")

    updates = {}
    dashboards = 0
    for directory in (NEXT / "server/app", NEXT / "server/pages"):
        for path in directory.rglob("*"):
            if not path.is_file():
                continue
            original = updated = path.read_bytes()
            for old, new in replacements.items():
                if old != new:
                    updated = updated.replace(old, new)
            for name, (target, _, _, _) in assets.items():
                if target.name.encode("ascii") in updated:
                    files = counts[name]
                    files[path.suffix] = files.get(path.suffix, 0) + 1
            if len(updated) != len(original):
                raise ValueError(f"Changing the size of {path} is unsafe")
            # Only literal HTML can grow. Do not resize embedded RSC records.
            if path.name == 'dashboard.html':
                dashboards += 1
                updated = repository_link(updated, html=True)
            if updated != original:
                updates[path] = updated
    if dashboards != EXPECTED['2104qeq0wn4el.js']['.html']:
        raise ValueError("Unexpected number of pre-rendered dashboards")
    for name in HEADER_CHUNKS:
        path = NEXT / 'server/chunks/ssr' / name
        original = path.read_bytes()
        updated = repository_link(original)
        if updated != original:
            updates[path] = updated
    for name, expected in EXPECTED.items():
        if counts[name] != expected:
            raise ValueError(f"Unexpected references to {name}: {counts[name]}, expected {expected}")
    return updates, counts


def build(dry_run):
    prior = json.loads(STATE.read_bytes()) if STATE.is_file() else {}
    if 'zh_ui' in prior:
        raise ValueError('此控制台已中文化，请使用配套的控制台补丁更新，避免覆盖已安装的定制页面。')
    version = json.loads((PACKAGE / "package.json").read_bytes())["version"]
    theme = (ROOT / "theme.css").read_bytes().removeprefix(b"\xef\xbb\xbf")
    if not theme.decode("utf-8").strip():
        raise ValueError("theme.css is empty")

    prefix = SOURCE.read_bytes() + b"\n/* Hindsight local theme */\n"
    assets = {SOURCE.name: prepare_asset(SOURCE, prefix, theme)}
    for name in EXPECTED:
        if not name.endswith(".js"):
            continue
        # Always transform the pristine bundle, never a previous local build.
        source = CHUNKS / name
        original = source.read_bytes().decode("utf-8")
        patched = render_js(name, original)
        if not patched.strip() or patched == original:
            raise ValueError(f"Missing UI changes in {name}")
        marker = f"/* Hindsight local script: {name} */\n".encode("ascii")
        body = patched.encode("utf-8")
        if name == PICKER:
            body = repository_link(body)
        assets[name] = prepare_asset(source, marker, body)

    updates, counts = plan_updates(assets)
    target, _, digest, _ = assets[SOURCE.name]
    state = {
        "version": version,
        "source_css": SOURCE.name,
        "css": target.name,
        "sha256": digest,
        "theme_sha256": hashlib.sha256(theme).hexdigest(),
        "files": counts[SOURCE.name],
        "scripts": {
            name: {"file": path.name, "sha256": sha, "files": counts[name]}
            for name, (path, _, sha, _) in assets.items() if name.endswith(".js")
        },
    }
    # A theme rebuild does not own the memory table chunk or its two routes.
    if 'memory_dates' in prior:
        from memory_dates import ASSET
        state['scripts'][ASSET] = prior['scripts'][ASSET]
        state['memory_dates'] = prior['memory_dates']
    if 'refresh_all' in prior:
        from refresh_all import ASSET
        state['scripts'][ASSET] = prior['scripts'][ASSET]
        state['refresh_all'] = prior['refresh_all']
    report = (json.dumps(state, indent=2) + "\n").encode("utf-8")
    for name, (path, _, _, _) in assets.items():
        print(f"{name} -> {path.name}, {counts[name]}")
    print(f"{'Preview' if dry_run else 'Build'}: {len(updates)} files to update")
    if updates and (NEXT / "server/route-cache").exists():
        print("Clear the local Next.js route-cache after stopping the UI, before restarting it.")
    if not dry_run:
        # Publish every new asset before changing any page or manifest reference.
        for path, content, _, _ in assets.values():
            if not path.exists():
                save(path, content)
        for path, content in updates.items():
            save(path, content)
        if not STATE.exists() or STATE.read_bytes() != report:
            save(STATE, report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="check inputs and report changes without writing")
    build(parser.parse_args().dry_run)
