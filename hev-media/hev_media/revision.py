"""A revision owns one directory. Only incomplete revisions accept writes."""
import fcntl
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
from tempfile import NamedTemporaryFile, TemporaryDirectory
import time

from .timeline import assemble, probe


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read(path):
    return json.loads(path.read_text())


def save(path, value):
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        json.dump(value, stream, indent=2)
    tmp.replace(path)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def token(value):
    require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", value),
            f"invalid identifier: {value}")


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def validate(project):
    require(isinstance(project, dict) and isinstance(project.get("roots"), dict)
            and isinstance(project.get("sources"), dict) and isinstance(project.get("shots"), list),
            "expected project object with roots, sources and shot list")
    require(type(project.get("version")) is int and set(project) == {"version", "roots", "sources", "shots"} and project["version"] == 1,
            "expected version 1, roots, sources and shots")
    for host, root in project["roots"].items():
        token(host)
        require(Path(root).is_absolute(), "use absolute source roots")
    for key, name in project["sources"].items():
        token(key)
        require(name and not Path(name).is_absolute() and ".." not in Path(name).parts,
                "use relative source paths under the root")
    seen = set()
    for shot in project["shots"]:
        require(set(shot) == {"id", "source", "start", "length", "gain", "keys"}, "invalid shot fields")
        name = shot["id"]
        token(name)
        require(name.lower() not in seen, f"duplicate shot {name}")
        seen.add(name.lower())
        require(shot["source"] in project["sources"], f"unknown source for {name}")
        start, length = shot["start"], shot["length"]
        require(type(start) is int and start >= 30 and type(length) is int and length > 0,
                f"{name}: invalid frame range or insufficient head handle")
        require(number(shot["gain"]) and abs(shot["gain"]) <= 96, f"{name}: invalid gain")
        previous = -1
        require(isinstance(shot["keys"], list) and shot["keys"], f"{name}: missing framing keys")
        for key in shot["keys"]:
            require(isinstance(key, list) and len(key) == 4, f"{name}: expected [frame,yaw,pitch,fov]")
            frame, yaw, pitch, fov = key
            require(type(frame) is int and previous < frame <= length and
                    all(map(number, (yaw, pitch, fov))) and 0 < fov < 180 and abs(pitch) <= 90,
                    f"{name}: invalid framing key at {frame}")
            previous = frame
    require(seen and project["roots"], "provide shots and host roots")
    return project


def inventory(project):
    return ["preview.mov", "preview.mp4", "timeline.fcpxml"] + [
        f"media/{s['id']}.mov" for s in project["shots"]]


def verify(folder):
    state = read(folder / "revision.json")
    require(state["status"] == "done", "incomplete revision: resume render first")
    files = state["files"]
    require(set(files) == set(inventory(validate(state["project"]))), "invalid inventory")
    for name, expected in files.items():
        path = folder / name
        require(path.resolve().is_relative_to(folder.resolve()) and digest(path) == expected,
                f"integrity failure: {name}")
    return state


def inputs(project, host):
    require(host in project["roots"], f"configure source root for {host}")
    root = Path(project["roots"][host]).resolve()
    paths, hashes, tracks = {}, {}, {}
    for shot in project["shots"]:
        key = shot["source"]
        path = (root / project["sources"][key]).resolve()
        require(path.is_relative_to(root) and path.is_file(), f"missing or unsafe source {key}: {path}")
        if key not in paths:
            paths[key] = path
            hashes[key] = digest(path)
            tracks[key] = [s for s in probe(path) if s["codec_type"] == "video"]
        video = tracks[key]
        require(len(video) == 2 and all((v["width"], v["height"], v["r_frame_rate"]) ==
                (4096, 1344, "30000/1001") and int(v["nb_frames"]) >= shot["start"]+shot["length"]+30
                for v in video), f"{key}: expected dual MAX2 tracks with 30-frame handles")
    return paths, hashes


def status(folder):
    state = read(folder / "revision.json")
    if state["status"] not in ("done", "interrupted"):
        # A killed process cannot update the journal. Its lock is released.
        with (folder / ".lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return state
            state = read(folder / "revision.json")
            if state["status"] not in ("done", "interrupted"):
                state.update(status="interrupted", detail="no active renderer; resume render")
    return state


def render(project, folder, host, reuse=None):
    paths, hashes = inputs(project, host)
    # Increment when codec, timing or projection semantics change.
    identity = dict(project=project, sources=hashes, engine=2)
    manifest = folder / "revision.json"
    if not folder.exists():
        folder.mkdir(parents=True)
        save(manifest, dict(**identity, status="pending", takes={}))
    require(manifest.is_file() and not manifest.is_symlink(),
            "existing directory is not a revision; select a new folder")
    with (folder / ".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("renderer already active; check status") from None
        state = read(manifest)
        require(all(state[k] == v for k, v in identity.items()), "inputs changed: choose a new revision directory")
        if state["status"] == "done":
            verify(folder)
            return dict(status="unchanged", folder=str(folder))
        require(not (folder / "media").is_symlink(), "unsafe media directory")
        prior = verify(reuse) if reuse else None

        def record(status, detail=""):
            state.update(status=status, detail=detail)
            save(manifest, state)
            with (folder / "events.log").open("a") as log:
                print(time.time(), status, detail, file=log)

        try:
            from .projection import compile_map, render_take
            (folder / "media").mkdir(exist_ok=True)
            with TemporaryDirectory(dir=folder) as scratch:
                tmp = Path(scratch)
                lib = None
                for shot in project["shots"]:
                    name, source = shot["id"], shot["source"]
                    dest = folder / "media" / (name+".mov")
                    key = [identity["engine"], hashes[source], shot]
                    current = state["takes"].get(name, {})
                    if current.get("key") == key and dest.exists() and digest(dest) == current["sha256"]:
                        continue
                    staged = tmp / dest.name
                    if prior and prior["takes"].get(name, {}).get("key") == key:
                        record("reusing", name)
                        shutil.copyfile(reuse / "media" / dest.name, staged)
                        require(digest(staged) == prior["takes"][name]["sha256"], "reuse checksum mismatch")
                    else:
                        record("rendering", name)
                        lib = lib or compile_map(tmp)
                        render_take(lib, paths[source], shot, staged)
                    staged.replace(dest)
                    state["takes"][name] = dict(key=key, sha256=digest(dest))
                    record("saved", name)
                record("assembling")
                assemble(folder, project["shots"], tmp)
                for name in ("preview.mov", "preview.mp4", "timeline.fcpxml"):
                    (tmp / name).replace(folder / name)
            state["files"] = {n:digest(folder / n) for n in inventory(project)}
            record("done")
            return dict(status="done", folder=str(folder))
        except BaseException as exc:
            record("interrupted", str(exc) or type(exc).__name__)
            raise


def revise(folder, output, shot_id, keys):
    project = verify(folder)["project"]
    shot = next((s for s in project["shots"] if s["id"] == shot_id), None)
    require(shot, f"unknown shot {shot_id}")
    shot["keys"] = keys
    validate(project)
    with output.open("x") as stream:
        json.dump(project, stream, indent=2)
    return dict(project=str(output), changed=shot_id)


def pull(folder, destination):
    from xml.etree import ElementTree as xml

    state = verify(folder)
    destination.mkdir(parents=True)
    (destination / "media").mkdir()
    for name, expected in state["files"].items():
        target = destination / name
        shutil.copyfile(folder / name, target)
        require(digest(target) == expected, f"transfer checksum mismatch: {name}")
    path = destination / "timeline.fcpxml"
    tree = xml.parse(path)
    reps = tree.findall("./resources/asset/media-rep")
    shots = state["project"]["shots"]
    require(len(reps) == len(shots), "timeline asset count mismatch")
    for rep, shot in zip(reps, shots):
        rep.set("src", (destination / "media" / (shot["id"]+".mov")).as_uri())
    path.write_text('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n'
                    + xml.tostring(tree.getroot(), encoding="unicode"))
    state["files"][path.name] = digest(path)
    save(destination / "revision.json", state)
    verify(destination)
    return dict(status="verified", folder=str(destination))
