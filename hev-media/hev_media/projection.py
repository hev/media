import subprocess as sp
import numpy as np
import cv2
from scipy.spatial.transform import Rotation as R
from scipy.ndimage import gaussian_filter1d
import ctypes as ct
from pathlib import Path

from .timeline import validate_take


def metadata(f):
    b = sp.check_output(['ffmpeg', '-v', 'error', '-i', f,
        '-map', '0:3', '-c', 'copy', '-f', 'data', '-'])

    def get(key):
        i = 0
        rows = []
        while (i := b.find(key + b's', i)) >= 0:
            w = b[i + 5]
            n = int.from_bytes(b[i + 6:i + 8], 'big')
            i += 8
            rows.append(np.frombuffer(b[i:i + w * n], '>i2').reshape(n, -1) / 32767)
        if not rows:
            raise ValueError(f"missing signed GPMF field {key!r}")
        return np.concatenate(rows)
    return [get(k) for k in (b'CORI', b'GRAV')]


def bases(f):
    """Level to gravity and smooth forward heading in world coordinates."""
    c, g = metadata(f)
    g /= np.linalg.norm(g, axis=1)[:, None]
    r = R.from_quat(c, scalar_first=True).as_matrix()
    z = gaussian_filter1d(r.transpose(0, 2, 1)[:, :, 2], 18, axis=0)
    z = (r @ z[:, :, None])[:, :, 0]
    x = np.cross(g, z)
    x /= np.linalg.norm(x, axis=1)[:, None]
    return np.stack([x, g, np.cross(x, g)], axis=2)


def compile_map(directory):
    path = directory / 'projection.so'
    sp.run(['c++', '-std=c++17', '-O3', '-ffast-math', '-shared', '-fPIC', Path(__file__).with_name('map.cpp'), '-o', path], check=True)
    lib = ct.CDLL(str(path))
    lib.build.restype = None
    return lib


def view(lib, im, b, angles, h):
    yaw, pitch, fov = angles
    s = im.shape[1] // 128
    im = im.copy()
    # Blend the two duplicated strips at each lens seam before remapping.
    for mid in [int(21.5 * s), int(106.5 * s)]:
        a, both = (im[:, mid - s:mid], im[:, mid:mid + s])
        w = np.linspace(0, 1, s, dtype='f')[None, :, None]
        a[:] = both[:] = a * (1 - w) + both * w
    b = np.ascontiguousarray(b @ R.from_euler('YX', [yaw, pitch], degrees=True).as_matrix(), dtype='f')
    w = h * 9 // 16
    m = np.empty((h, w, 2), 'f')
    lib.build(ct.c_void_p(m.ctypes.data), ct.c_void_p(b.ctypes.data), w, h, ct.c_float(h / 2 / np.tan(np.deg2rad(fov / 2))), ct.c_float(im.shape[1] / 4096))
    return cv2.remap(im, m, None, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


def render_take(lib, f, shot, path):
    start, length, keys = (shot['start'], shot['length'], shot['keys'])
    bs = bases(f)
    if len(bs) < start + length + 30 or not np.isfinite(bs[start - 30:start + length + 30]).all():
        raise ValueError('missing or invalid camera motion samples')
    fps = 30000 / 1001
    seek = str((start - 30) / fps)
    size = length + 60
    decode = [
        'ffmpeg', '-v', 'error',
        '-ss', seek, '-i', f,
        '-filter_complex', '[0:v:0][0:v:1]vstack,scale=in_range=full:out_range=full:in_color_matrix=bt709',
        '-frames:v', str(size), '-pix_fmt', 'bgr24', '-f', 'rawvideo', '-'
    ]
    encode = [
        'ffmpeg', '-y', '-v', 'error', '-f', 'rawvideo', '-pix_fmt', 'bgr24',
        '-s', '1080x1920', '-r', '30000/1001', '-i', '-', '-ss', seek, '-t', str(size / fps), '-i', f, '-map', '0:v', '-map', '1:a:0', '-map_metadata', '-1',
        '-vf', 'scale=out_color_matrix=bt709:out_range=tv,format=yuv422p10le',
        '-color_primaries', 'bt709', '-color_trc', 'bt709', '-colorspace', 'bt709',
        '-c:v', 'prores_ks', '-profile:v', '1', '-c:a', 'pcm_s16le', path
    ]
    with sp.Popen(decode, stdout=sp.PIPE) as dec, sp.Popen(encode, stdin=sp.PIPE) as enc:
        t, *ang = np.array(keys).T
        for k in range(size):
            im = np.frombuffer(dec.stdout.read(4096 * 2688 * 3), np.uint8).reshape(2688, 4096, 3)
            enc.stdin.write(view(lib, im, bs[start - 30 + k], [np.interp(k - 30, t, a) for a in ang], 1920).tobytes())
    if dec.returncode or enc.returncode:
        raise RuntimeError('take codec failed')
    validate_take(path, length)
