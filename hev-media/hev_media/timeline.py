"""Frame-accurate adaptation of the video kit's FCPXML spine for 29.97."""
import json
import subprocess as sp
import xml.etree.ElementTree as E


def probe(path):
    return json.loads(sp.check_output(['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', str(path)]))['streams']


def validate_take(path, length):
    v, a = probe(path)[:2]
    frames = length + 60
    if not (
        int(v['nb_frames']) == frames and v['r_frame_rate'] == '30000/1001'
        and v['codec_tag_string'] == 'apcs' and (v['width'], v['height']) == (1080, 1920)
        and a['codec_name'] == 'pcm_s16le' and a['channels'] == 2
        and a['sample_rate'] == '48000' and abs(float(a['duration']) - frames * 1001 / 30000) < 0.002
    ):
        raise ValueError(f'invalid take format or timing: {path.name}')


def assemble(root, shots, out):

    def ts(n):
        return f'{n * 1001}/30000s'
    x = E.Element('fcpxml', version='1.9')
    r = E.SubElement(x, 'resources')
    E.SubElement(r, 'format', id='r1', frameDuration=ts(1), width='1080', height='1920', colorSpace='1-1-1 (Rec. 709)')
    p = E.SubElement(E.SubElement(E.SubElement(x, 'library'), 'event', name='Media'), 'project', name='Edit')
    seq = E.SubElement(p, 'sequence', format='r1', tcStart='0s', tcFormat='NDF', audioLayout='stereo', audioRate='48k')
    s = E.SubElement(seq, 'spine')
    args = []
    filters = []
    pairs = ''
    pos = 0
    for i, shot in enumerate(shots):
        name, length, gain = (shot['id'], shot['length'], shot['gain'])
        path = root / 'media' / (name + '.mov')
        validate_take(path, length)
        ref = f'r{i + 2}'
        asset = E.SubElement(r, 'asset', id=ref, name=path.name, start='0s', duration=ts(length + 60), hasVideo='1', hasAudio='1', format='r1', audioSources='1', audioChannels='2', audioRate='48000')
        E.SubElement(asset, 'media-rep', kind='original-media', src=path.as_uri())
        clip = E.SubElement(s, 'asset-clip', ref=ref, name=path.name, offset=ts(pos), start=ts(30), duration=ts(length), tcFormat='NDF')
        E.SubElement(clip, 'adjust-volume', amount=f'{gain}dB')
        pos += length
        args += ['-i', str(path)]
        # 48 kHz at 30000/1001 gives 1601.6 samples per frame.
        filters += [
            f'[{i}:v]trim=start_frame=30:end_frame={length + 30},setpts=PTS-STARTPTS[v{i}]',
            f'[{i}:a]atrim=start_sample=48048:end_sample={round((length + 30) * 1601.6)},asetpts=PTS-STARTPTS,volume={gain}dB[a{i}]'
        ]
        pairs += f'[v{i}][a{i}]'
    seq.set('duration', ts(pos))
    E.indent(x)
    (out / 'timeline.fcpxml').write_text('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n' + E.tostring(x, encoding='unicode'))
    filters.append(pairs + f'concat=n={i + 1}:v=1:a=1[v][a]')
    sp.run(['ffmpeg', '-v', 'error', '-y', *args, '-filter_complex', ';'.join(filters),
            '-map', '[v]',
            '-map', '[a]',
            '-r', '30000/1001', '-c:v', 'libx264', '-preset', 'fast', '-crf', '16', '-pix_fmt', 'yuv420p',
            '-c:a', 'aac', '-b:a', '256k',
            '-movflags', '+faststart', str(out / 'preview.mp4')], check=True)
    sp.run(['ffmpeg', '-v', 'error', '-y', '-i', out / 'preview.mp4', '-c:v', 'copy',
            '-c:a', 'pcm_s16le', '-t', str(pos * 1001 / 30000),
            '-movflags', '+faststart', out / 'preview.mov'], check=True)
    for ext in ['mov', 'mp4']:
        video, audio = probe(out / f'preview.{ext}')[:2]
        if int(video['nb_frames']) != pos or abs(float(audio['duration']) - pos * 1001 / 30000) > 0.002:
            raise ValueError('preview duration mismatch')
