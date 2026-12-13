# hev-media

Render a portrait edit from dual-track MAX2 originals on a local Mac or Linux
worker. Local commands run without Kit, an agent, a GUI or a media server.
Use a private working directory outside the checkout for all projects,
receipts and outputs. These include absolute paths and creative decisions.

## Setup

Use Python 3.11+, a C++17 compiler named `c++`, FFmpeg with libx264 and
prores_ks, and ffprobe. From this directory, install into a virtual environment
with `python -m pip install .`. With the dependencies already installed,
`python -m hev_media` from this directory also works. Run `python -m unittest -v`
for synthetic tests including a native render and simulated Kit failures.

## Project

Save a file like this as `cut.json` in private storage. Replace the example
roots and file names. Each source ID maps to one relative file under the
selected host root. Keep IDs stable when moving storage.

```json
{
  "version": 1,
  "roots": {"desk": "/mnt/camera", "worker": "/srv/camera"},
  "sources": {"a": "roll/sample.360"},
  "shots": [
    {"id": "pan", "source": "a", "start": 90, "length": 120, "gain": 2,
     "keys": [[0, 0, 0, 95], [120, 20, 3, 90]]}
  ]
}
```

Shots play in array order. IDs start with an ASCII letter or digit and can
also contain dots, hyphens and underscores. Frames are zero-based, end
exclusive. Leave 30 frames on both sides of every range. A key specifies
relative frame, rightward yaw, upward pitch and vertical field of view in
degrees. Frames increase strictly from within [0, length]. Angles interpolate
linearly and hold beyond the end keys. Use continuous yaw across a wrap.

The renderer expects two 4096×1344 video tracks at 30000/1001, signed
CORI and GRAV camera samples on stream 3 and a stereo 48 kHz first audio
track. It levels to gravity, smooths heading, blends lens seams and projects
each frame to 1080×1920. This fixed layout cannot handle arbitrary spherical
formats. Stitching artifacts and parallax may remain near seams.

## Render and revise

Run from the private directory with the installed command.

```sh
hev-media render cut.json r1 --host desk --json
hev-media status r1
hev-media inspect r1 --json
hev-media revise r1 next.json --shot pan --keys '[[0,5,0,95],[120,20,3,90]]'
hev-media render next.json r2 --host desk --reuse r1
hev-media pull r2 "local review"
```

* A new directory is a new revision. Watch `events.log` or use `show`
  (alias `status`) for the project snapshot, progress, checksums and errors.
  After interruption repeat the same render. The lock protects concurrent
  writers. Completed takes are reusable only with matching engine version,
  source SHA-256, shot settings and output checksum. Keep sources read-only
  during a run. Pin tool versions for reproducible results across hosts.
* A completed render verifies and returns unchanged. Changed inputs or
  corrupt completed media require a fresh destination. `revise` writes a new
  project exclusively. `--reuse` verifies the prior revision and copies
  matching takes before rebuilding the previews and timeline.
* `media/` contains separate ProRes 422 LT takes with handles and original
  PCM levels. The FCPXML 1.9 spine and H.264 MP4/AAC and QuickTime MOV/PCM
  reviews apply per-shot gain in dB. The MOV uses the MP4 video stream and
  decoded review audio. `inspect` verifies SHA-256 and reports both reviews'
  stream metadata. Open `preview.mov` to review.
* Use an authorized mount or existing transfer tool to stage a complete,
  trusted revision. `pull` accepts a local or mounted directory, verifies
  the inventory, copies to a new directory, rewrites the FCPXML file URLs
  and verifies the result. A failed copy can leave a partial directory.
  Use a fresh destination. The timeline and previews work without originals.
  Checksums detect corruption. They do not authenticate an untrusted sender.

## Optional Kit worker

Provision the CLI and stage the project and originals on the worker first.
Select an existing dispatch repo and base. Use a unique run name and
a new local receipt. The worker host must match a project root key.

```sh
hev-media dispatch receipt.json /srv/edit/cut.json /srv/edit/r1 \
  --name sample-r1 --host worker --repo edits --base main --model "$MODEL" --json
hev-media reconnect receipt.json --json
```

Admission calls `hev dispatch ORDER --host HOST --json` once. Kit owns
scheduling. The receipt records the host and run name before submission,
including ambiguous failures. Reconnect calls `hev dispatch show NAME
--host HOST --json` once and never relaunches. Check Kit before using a
fresh receipt after a failed admission. Worker success is a dispatch result.
Verify the actual revision with inspect or pull. No media moves via dispatch.

Commands emit JSON, compact with `--json`. Exit codes are 0 for success
(including running or launch-unconfirmed queries), 1 for execution or
validation errors, 2 for argument errors and 130 for keyboard interruption.
Runtime errors go to stderr as JSON and tools may print diagnostics there.
