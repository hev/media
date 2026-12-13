"""Synthetic projects and a fake public Kit executable. Never dispatch real work."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from hev_media import revision


class Media(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.folder = self.root / "render"
        self.source = self.root / "input.360"
        self.project = dict(version=1, roots={"local":str(self.root)},
                            sources={"a":self.source.name}, shots=[
            dict(id=name, source="a", start=40, length=4, gain=2, keys=[[0, 0, 0, 90]])
            for name in ("first", "second")])
        self.file = self.root / "project.json"
        self.file.write_text(json.dumps(self.project))
        self.env = dict(os.environ, PATH=str(self.root)+os.pathsep+os.environ["PATH"])

    def cli(self, *args, code=0):
        result = subprocess.run([sys.executable, "-m", "hev_media", *args, "--json"],
                                env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, code, result)
        return json.loads(result.stderr if code else result.stdout)

    def test_invalid_project_and_missing_input(self):
        args = ("render", self.file, self.folder, "--host", "local")
        self.assertIn("missing", self.cli(*args, code=1)["error"])
        for field, value in [("id", "../escape"), ("length", 0), ("start", 29),
                            ("keys", [[1, 0, 0, 90], [0, 1, 2, 90]]), ("gain", float("inf"))]:
            shot = dict(self.project["shots"][0], **{field:value})
            self.file.write_text(json.dumps(dict(self.project, shots=[shot])))
            self.assertTrue(self.cli(*args, code=1)["error"])
        self.assertFalse(self.folder.exists())

    def test_resume_invalidation_and_integrity(self):
        self.source.write_bytes(b"synthetic")
        calls = []

        def take(lib, src, shot, path):
            calls.append(shot["id"])
            if len(calls) == 2:
                raise KeyboardInterrupt
            path.write_bytes(b"test")

        def assemble(root, shots, out):
            for name in ("preview.mp4", "preview.mov"):
                (out / name).write_bytes(b"review")
            (out / "timeline.fcpxml").write_text(
                "<fcpxml><resources>"+'<asset><media-rep/></asset>'*2+"</resources></fcpxml>")

        track = dict(codec_type="video", width=4096, height=1344, r_frame_rate="30000/1001", nb_frames=80)
        args = (self.project, self.folder, "local")
        with patch("hev_media.revision.probe", return_value=[track]*2), \
             patch("hev_media.projection.compile_map"), \
             patch("hev_media.projection.render_take", take), \
             patch("hev_media.revision.assemble", assemble):
            with self.assertRaises(KeyboardInterrupt):
                revision.render(*args)
            self.assertEqual(self.cli("status", self.folder)["status"], "interrupted")
            revision.render(*args)
            self.assertEqual(revision.render(*args)["status"], "unchanged")
            self.assertEqual(calls, ["first", "second", "second"])
            self.source.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "inputs changed"):
                revision.render(*args)
        new = self.root / "next.json"
        self.cli("revise", self.folder, new, "--shot", "second", "--keys", "[[0,2,0,90]]")
        self.assertEqual(revision.read(new)["shots"][1]["keys"][0][1], 2)
        dest = self.root / "with space"
        self.cli("pull", self.folder, dest)
        self.assertIn(dest.as_uri(), (dest / "timeline.fcpxml").read_text())
        self.cli("pull", self.folder, dest, code=1)
        (dest / "preview.mov").write_bytes(b"broken")
        self.assertIn("integrity", self.cli("pull", dest, self.root / "bad", code=1)["error"])

    def test_synthetic_dual_track_render(self):
        import numpy as np
        # Exercise the native projection and both codecs without camera files.
        subprocess.run([
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i",
            "color=blue:s=4096x1344:r=30000/1001:d=4", "-f", "lavfi", "-i",
            "sine=frequency=440:sample_rate=48000:duration=4",
            "-map", "0:v", "-map", "0:v", "-map", "1:a",
            "-c:v", "libx264", "-preset", "ultrafast", "-ac", "2",
            "-c:a", "pcm_s16le", "-f", "mov", self.source], check=True)
        motion = (np.tile([1., 0., 0., 0.], (120, 1)), np.tile([0., 1., 0.], (120, 1)))
        self.project["shots"] = [dict(self.project["shots"][0], length=30)]
        with patch("hev_media.projection.metadata", return_value=motion):
            revision.render(self.project, self.folder, "local")
        reviews = self.cli("inspect", self.folder)["reviews"]
        for name, codec in [("preview.mp4", "aac"), ("preview.mov", "pcm_s16le")]:
            video, audio = reviews[name][:2]
            self.assertEqual(video["nb_frames"], "30")
            self.assertEqual(audio["codec_name"], codec)

    def test_admission_reconnect_and_failure(self):
        fake = self.root / "hev"
        with os.fdopen(os.open(fake, os.O_CREAT|os.O_WRONLY, 0o700), "w") as stream:
            stream.write("""#!/bin/sh
echo "$@" >> "$TRACE"
if [ "$MODE" = offline ]; then echo offline >&2; exit 1; fi
if [ "$2" = show ]; then echo "$RESPONSE"; else echo admitted; fi
""")
        trace = self.root / "calls"
        receipt = self.root / "receipt"
        self.env.update(TRACE=str(trace), RESPONSE='{"active":true}')
        def submit(path, code=0):
            return self.cli("dispatch", path, self.file, self.folder, "--host", "worker",
                            "--repo", "edits", "--base", "main", "--model", "model-a",
                            "--name", "cut-a", code=code)
        self.assertEqual(submit(receipt)["status"], "admitted")
        self.assertIn("model: model-a", (self.root / "receipt.md").read_text())
        submit(receipt, 1)
        self.assertEqual(self.cli("reconnect", receipt)["status"], "running")
        self.assertEqual(trace.read_text().splitlines(), [
            f"dispatch {receipt}.md --host worker --json",
            "dispatch show cut-a --host worker --json"])
        for code in (0, 1):
            result = json.dumps(dict(end="finished", exit_code=code))
            self.env["RESPONSE"] = json.dumps({"files":{"result.json":result}})
            reply = self.cli("reconnect", receipt, code=code)
            self.assertIn("error" if code else "status", reply)
        self.env["MODE"] = "offline"
        self.assertIn("offline", self.cli("reconnect", receipt, code=1)["error"])
        pending = self.root / "pending"
        self.assertIn("offline", submit(pending, 1)["error"])
        self.assertEqual(revision.read(pending)["name"], "cut-a")


if __name__ == "__main__":
    unittest.main()
