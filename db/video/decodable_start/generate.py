#!/usr/bin/env python3
"""Regenerates the clips of db/video/decodable_start and checks them.

Needs Python 3, PyAV 14 or newer (``pip install "av>=14"``) with libx264 and libx265 (the PyPI
wheels have both), and the source clips (``git lfs pull``).

Each clip is an H.264 or HEVC stream that starts with pictures that no decoder can output, as they
refer to pictures that are not in the stream. Most are copies, without re-encoding, of packets of
../non_idr_keyframes/open_gop_h264.mp4, ../non_idr_keyframes/open_gop_hevc.mp4 or
../mpegts/test_1_mid_gop.ts. hevc_radl.ts and h264_gdr_then_idr.ts are made from the frames of
open_gop_h264.mp4 re-encoded to temporary files, as no clip of db/video has RADL pictures or
gradual decoding refresh. README.rst describes each clip.

Usage: python3 generate.py [--video-dir VIDEO_DIR] [--out-dir OUT_DIR]
"""

import argparse
import os
import re
import sys
import tempfile

import av

HERE = os.path.dirname(os.path.abspath(__file__))
H264_SRC = 'non_idr_keyframes/open_gop_h264.mp4'
HEVC_SRC = 'non_idr_keyframes/open_gop_hevc.mp4'
MID_GOP_SRC = 'mpegts/test_1_mid_gop.ts'

# NAL unit types
H264_SLICE, H264_IDR, H264_SEI, H264_SPS, H264_PPS = 1, 5, 6, 7, 8
HEVC_RADL = (6, 7)
HEVC_RASL = (8, 9)
HEVC_IDR_W_RADL, HEVC_CRA = 19, 21
HEVC_IRAP = range(16, 24)
# slice_type % 5
SLICE_P, SLICE_B, SLICE_I = 0, 1, 2

# The re-encoded clips. One thread, so that the encoders write the same stream on every run
X264_GDR = {'x264-params': 'intra-refresh=1:keyint=20', 'threads': '1'}
X265_RADL = {
    'x265-params': 'log-level=none:keyint=24:min-keyint=24:scenecut=0:no-open-gop=1:radl=2:'
    'bframes=3:frame-threads=1:pools=none',
}


def check_not_lfs_pointer(path):
    with open(path, 'rb') as f:
        if f.read(7) == b'version':
            sys.exit(f'{path} is a Git LFS pointer, run "git lfs pull" or pass --video-dir')


def packets_of(path):
    """(data, pts, dts, key, duration) of the packets of the video stream, in decoding order; the
    time base, the codec name and the extradata"""
    check_not_lfs_pointer(path)
    with av.open(path) as src:
        stream = src.streams.video[0]
        packets = [
            (bytes(p), p.pts, p.dts, p.is_keyframe, p.duration) for p in src.demux(stream) if p.size
        ]
        extradata = bytes(stream.codec_context.extradata or b'')
        return packets, stream.time_base, stream.codec_context.name, extradata


def nal_units(data, annex_b):
    """The NAL units of a packet: after start codes (Annex B), or after 4-byte lengths"""
    if annex_b:
        return [n.rstrip(b'\0') for n in re.split(b'\0\0\1', data)[1:] if n.rstrip(b'\0')]
    nals, pos = [], 0
    while pos + 4 <= len(data):
        size = int.from_bytes(data[pos : pos + 4], 'big')
        nals.append(data[pos + 4 : pos + 4 + size])
        pos += 4 + size
    return nals


def nal_types(data, codec, annex_b):
    if codec == 'h264':
        return [n[0] & 0x1F for n in nal_units(data, annex_b)]
    return [(n[0] >> 1) & 0x3F for n in nal_units(data, annex_b)]


def hevc_picture_type(data, annex_b):
    """The NAL unit type of the first VCL NAL unit of an HEVC packet"""
    return next(t for t in nal_types(data, 'hevc', annex_b) if t < 32)


def read_ue(bits, i):
    zeros = 0
    while bits[i + zeros] == '0':
        zeros += 1
    return int(bits[i + zeros : i + 2 * zeros + 1], 2) - 1, i + 2 * zeros + 1


def recovery_frame_counts(data, annex_b):
    """The recovery_frame_cnt of the recovery point SEI messages of an H.264 packet"""
    counts = []
    for nal in nal_units(data, annex_b):
        if nal[0] & 0x1F != H264_SEI:
            continue
        rbsp = re.sub(b'\0\0\3', b'\0\0', nal[1:])  # without emulation prevention bytes
        i = 0
        while i < len(rbsp) and rbsp[i] != 0x80:  # until rbsp_trailing_bits
            payload_type = payload_size = 0
            while rbsp[i] == 0xFF:
                payload_type, i = payload_type + 255, i + 1
            payload_type, i = payload_type + rbsp[i], i + 1
            while rbsp[i] == 0xFF:
                payload_size, i = payload_size + 255, i + 1
            payload_size, i = payload_size + rbsp[i], i + 1
            if payload_type == 6:  # recovery point: recovery_frame_cnt, ue(v), first
                bits = ''.join(f'{b:08b}' for b in rbsp[i : i + payload_size])
                counts.append(read_ue(bits, 0)[0])
            i += payload_size
    return counts


def h264_slice_type(data, annex_b):
    """The slice_type % 5 (P 0, B 1, I 2) of the first slice of an H.264 packet"""
    nal = next(n for n in nal_units(data, annex_b) if n[0] & 0x1F in (H264_SLICE, H264_IDR))
    bits = ''.join(f'{b:08b}' for b in re.sub(b'\0\0\3', b'\0\0', nal[1:16]))
    _, i = read_ue(bits, 0)  # first_mb_in_slice
    return read_ue(bits, i)[0] % 5


def avcc_to_annex_b(data, strip_sei=False):
    """The NAL units of an H.264 packet of an MP4 file, after start codes, without the SEI ones
    if strip_sei"""
    return b''.join(
        b'\0\0\0\1' + n
        for n in nal_units(data, False)
        if not (strip_sei and n[0] & 0x1F == H264_SEI)
    )


def avcc_parameter_sets(extradata):
    """The SPS and PPS of avcC extradata, after start codes"""
    out, pos = b'', 5
    for mask in (0x1F, 0xFF):  # numOfSequenceParameterSets, numOfPictureParameterSets
        count = extradata[pos] & mask
        pos += 1
        for _ in range(count):
            size = int.from_bytes(extradata[pos : pos + 2], 'big')
            out += b'\0\0\0\1' + extradata[pos + 2 : pos + 2 + size]
            pos += 2 + size
    return out


def remux_parts(parts, dst_path, strip_sei=(), repeat_parameter_sets=False):
    """Copies the packets of each part (src_path, first_packet, end_packet, in decoding order) one
    after the other to MPEG-TS, without re-encoding, with the timestamps moved so that the first dts
    is 0 and each part comes a frame after the part before. H.264 is converted to Annex B here, with
    the SPS and PPS before the first packet of each part (and before each keyframe if
    repeat_parameter_sets), and without the SEI of the packets in strip_sei (True: all), counted
    from the first packet of the part. The muxer adds an access unit delimiter to every packet and
    the parameter sets before the IDR (H.264) and IRAP (HEVC) pictures only."""
    out_packets, time_base = [], None
    for src_path, first_packet, end_packet in parts:
        packets, tb, codec, extradata = packets_of(src_path)
        assert time_base in (None, tb), (time_base, tb)
        time_base = tb
        part = packets[first_packet:end_packet]
        if codec == 'h264':
            parameter_sets = avcc_parameter_sets(extradata)
            part = [
                (
                    (parameter_sets if i == 0 or (repeat_parameter_sets and p[3]) else b'')
                    + avcc_to_annex_b(p[0], strip_sei=strip_sei is True or i in strip_sei),
                )
                + p[1:]
                for i, p in enumerate(part)
            ]
        offset = -min(p[2] for p in part)
        if out_packets:
            pts = sorted(p[1] for p in out_packets)
            offset += pts[-1] + min(b - a for a, b in zip(pts, pts[1:]))  # a frame after the last
        out_packets += [(d, pts + offset, dts + offset, k, dur) for d, pts, dts, k, dur in part]
    with av.open(parts[0][0]) as src, av.open(dst_path, 'w', format='mpegts') as out:
        out_stream = out.add_stream_from_template(src.streams.video[0])
        if out_stream.codec_context.name == 'libx265':
            # the stream gets an encoder that encodes nothing: keep x265 from printing its banner
            out_stream.codec_context.options = {'x265-params': 'log-level=none'}
        for data, pts, dts, key, duration in out_packets:
            packet = av.Packet(data)
            packet.stream = out_stream
            packet.time_base = time_base
            packet.pts, packet.dts, packet.duration = pts, dts, duration
            packet.is_keyframe = key
            out.mux(packet)


def remux_to_avi(src_path, dst_path):
    """Copies the packets of src_path to AVI, without re-encoding"""
    check_not_lfs_pointer(src_path)
    with av.open(src_path) as src, av.open(dst_path, 'w', format='avi') as out:
        stream = src.streams.video[0]
        out_stream = out.add_stream_from_template(stream)
        for packet in src.demux(stream):
            if packet.size:
                packet.stream = out_stream
                out.mux(packet)


def copy_packets(src_path, first_packet, dst_path, format):
    """Copies the packets of src_path from first_packet on (in decoding order) to `format`, without
    re-encoding and without converting them, with the timestamps moved so that the first pts is 0.
    The parameter sets stay in the extradata (avcC), as `ffmpeg -c copy` leaves them."""
    packets, time_base, _, extradata = packets_of(src_path)
    packets = packets[first_packet:]
    offset = -min(p[1] for p in packets)
    with av.open(src_path) as src, av.open(dst_path, 'w', format=format) as out:
        out_stream = out.add_stream_from_template(src.streams.video[0])
        # The stream gets an encoder, which would replace the extradata with its own headers: it
        # keeps the source's without a global header
        context = out_stream.codec_context
        context.flags = context.flags & ~av.codec.context.Flags.global_header
        context.extradata = extradata
        for data, pts, dts, key, duration in packets:
            packet = av.Packet(data)
            packet.stream = out_stream
            packet.time_base = time_base
            packet.pts, packet.dts, packet.duration = pts + offset, dts + offset, duration
            packet.is_keyframe = key
            out.mux(packet)


def reencode(src_path, dst_path, encoder, options, scale=1):
    """The frames of src_path re-encoded to MP4 with the encoder and its options, `scale` times
    their size, at 25 fps"""
    frames = decode_yuv(src_path)
    with av.open(dst_path, 'w', format='mp4') as out:
        stream = out.add_stream(encoder, rate=25)
        width, height = frames[0].shape[1], frames[0].shape[0] * 2 // 3
        stream.width, stream.height = width * scale, height * scale
        stream.pix_fmt = 'yuv420p'
        stream.codec_context.options = options
        for i, data in enumerate(frames):
            frame = av.VideoFrame.from_ndarray(data, format='yuv420p')
            if scale != 1:
                frame = frame.reformat(width=width * scale, height=height * scale)
            frame.pts = i
            for packet in stream.encode(frame):
                out.mux(packet)
        for packet in stream.encode():
            out.mux(packet)


def decode_yuv(path):
    """The frames that PyAV decodes, as YUV 4:2:0"""
    check_not_lfs_pointer(path)
    with av.open(path) as container:
        return [f.to_ndarray(format='yuv420p') for f in container.decode(video=0)]


def open_gop_keyframe(src_path, codec):
    """The first keyframe of a non-IDR clip that is not an IDR picture, and the end of the packets
    that follow it and are shown before it (its leading pictures)"""
    packets, _, _, _ = packets_of(src_path)
    idr = (H264_IDR,) if codec == 'h264' else (19, 20)
    first = next(
        i
        for i, p in enumerate(packets)
        if p[3] and not any(t in idr for t in nal_types(p[0], codec, False))
    )
    end = first + 1
    while packets[end][1] < packets[first][1]:
        end += 1
    assert end > first + 1, 'no leading pictures after the first open-GOP keyframe'
    return first, end


def generate(video_dir, out_dir, tmp_dir):
    """Writes the clips (see README.rst) to out_dir; the re-encoded clips that they are made of,
    and the reference clips that check() compares them with, to tmp_dir"""
    h264_src = os.path.join(video_dir, H264_SRC)
    hevc_src = os.path.join(video_dir, HEVC_SRC)
    out = lambda name: os.path.join(out_dir, name)  # noqa: E731
    tmp = lambda name: os.path.join(tmp_dir, name)  # noqa: E731
    h264_first, h264_end = open_gop_keyframe(h264_src, 'h264')  # the I-picture with recovery point
    hevc_first, _ = open_gop_keyframe(hevc_src, 'hevc')  # the CRA picture
    assert (h264_first, h264_end, hevc_first) == (10, 13, 10), (h264_first, h264_end, hevc_first)

    remux_parts([(h264_src, 1, h264_first)], out('h264_no_intra.ts'), strip_sei=True)
    remux_to_avi(os.path.join(video_dir, MID_GOP_SRC), out('h264_mid_gop.avi'))
    remux_parts([(hevc_src, hevc_first, None)], out('hevc_cra.ts'))
    remux_parts([(hevc_src, 1, None)], out('hevc_mid_gop.ts'))

    radl = tmp('hevc_radl.mp4')
    reencode(h264_src, radl, 'libx265', X265_RADL, scale=2)
    radl_packets, _, _, _ = packets_of(radl)
    radl_idr = [i for i, p in enumerate(radl_packets) if hevc_picture_type(p[0], False) == 19]
    assert radl_idr and radl_idr[0] > 1, radl_idr
    remux_parts([(radl, 1, None)], out('hevc_radl.ts'))
    remux_parts([(radl, radl_idr[0], None)], tmp('hevc_radl_from_idr.ts'))

    gdr = tmp('h264_gdr.mp4')
    reencode(h264_src, gdr, 'libx264', X264_GDR)
    remux_parts([(gdr, 1, None), (gdr, 0, None)], out('h264_gdr_then_idr.ts'))

    then_idr_ts = tmp('h264_open_gop_then_idr.ts')
    remux_parts([(h264_src, h264_first, h264_end), (h264_src, 0, None)], then_idr_ts)
    remux_to_avi(then_idr_ts, out('h264_open_gop_then_idr.avi'))

    remux_parts([(h264_src, h264_first, None)], out('h264_open_gop.ts'))
    remux_parts([(h264_src, h264_first, None)], out('h264_no_recovery_point.ts'), strip_sei=True)
    remux_parts(
        [(h264_src, 1, None)],
        out('h264_intra_after_lead_in.ts'),
        strip_sei=True,
        repeat_parameter_sets=True,
    )
    remux_parts(
        [(h264_src, 1, None)],
        out('h264_intra_before_recovery_point.ts'),
        strip_sei=[h264_first - 1],  # the I-picture after the lead-in
        repeat_parameter_sets=True,
    )
    remux_parts([(h264_src, 1, None)], out('h264_parameter_sets_in_lead_in.ts'))
    copy_packets(h264_src, h264_first, out('h264_open_gop.mp4'), 'mp4')


# clip -> (packets, the frames that a decoder that starts at the beginning of the clip outputs,
# the frames that PyAV decodes from the clip (None: more than that, as FFmpeg also outputs the
# pictures before an HEVC IRAP start, with made-up references, or starts at the first H.264
# recovery point of gradual decoding refresh), the clip whose frames (as PyAV decodes them) are the
# last frames that PyAV decodes from the clip, or that the decoder outputs if PyAV decodes none)
EXPECTED = {
    'h264_no_intra.ts': (9, 0, 0, None),
    'h264_mid_gop.avi': (42, 40, 40, None),
    'hevc_cra.ts': (54, 52, 52, None),
    'hevc_mid_gop.ts': (63, 52, None, 'hevc_cra.ts'),
    'hevc_radl.ts': (63, 42, None, 'tmp/hevc_radl_from_idr.ts'),
    'h264_gdr_then_idr.ts': (127, 64, None, 'tmp/h264_gdr.mp4'),
    'h264_open_gop_then_idr.avi': (67, 65, 65, None),
    'h264_open_gop.ts': (54, 52, 52, None),
    'h264_no_recovery_point.ts': (54, 52, 0, 'h264_open_gop.ts'),
    'h264_intra_after_lead_in.ts': (63, 52, 0, 'h264_open_gop.ts'),
    'h264_intra_before_recovery_point.ts': (63, 40, 40, None),
    'h264_parameter_sets_in_lead_in.ts': (63, 52, 52, 'h264_open_gop.ts'),
    'h264_open_gop.mp4': (54, 52, 52, 'h264_open_gop.ts'),
}


def slices_of(rows):
    """The slice NAL units of the packets of an H.264 Annex B clip"""
    return [n for r in rows for n in nal_units(r[0], True) if n[0] & 0x1F in (H264_SLICE, H264_IDR)]


def check_stream(name, rows, codec, extradata):
    """Checks the pictures that each clip needs; returns a description of them"""
    annex_b = not name.endswith('.mp4')
    types = [nal_types(r[0], codec, annex_b) for r in rows]
    if codec == 'hevc':
        pictures = [hevc_picture_type(r[0], annex_b) for r in rows]
        irap = [i for i, t in enumerate(pictures) if t in HEVC_IRAP]
        assert irap and irap[0] > 0 or name == 'hevc_cra.ts', f'{name}: starts at an IRAP picture'
        first = irap[0]
        assert pictures[first] == {'hevc_radl.ts': HEVC_IDR_W_RADL}.get(name, HEVC_CRA), name
        follow = HEVC_RADL if name == 'hevc_radl.ts' else HEVC_RASL
        lead = [i for i in range(first + 1, len(rows)) if pictures[i] in follow]
        assert lead[:2] == [first + 1, first + 2], f'{name}: no leading pictures after {first}'
        return f'IRAP pictures {irap} (first: type {pictures[first]}), leading pictures {lead[:2]}'

    idr = [i for i, t in enumerate(types) if H264_IDR in t]
    sps = [i for i, t in enumerate(types) if H264_SPS in t]
    counts = {i: c for i, r in enumerate(rows) if (c := recovery_frame_counts(r[0], annex_b))}
    slices = [h264_slice_type(r[0], annex_b) for r in rows]
    intra = [i for i, s in enumerate(slices) if s == SLICE_I]
    assert 0 not in idr, f'{name}: starts at an IDR picture'
    if name in ('h264_no_intra.ts', 'h264_no_recovery_point.ts', 'h264_intra_after_lead_in.ts'):
        assert not idr and not counts, f'{name}: an IDR picture or a recovery point'
    if name == 'h264_no_intra.ts':
        assert not intra, f'{name}: an I-picture'
        assert sps == [0], sps
    if name in ('h264_open_gop.ts', 'h264_open_gop.mp4'):
        assert not idr and counts[0] == [0] and slices[0] == SLICE_I, (idr, counts, slices[0])
    if name == 'h264_no_recovery_point.ts':
        assert intra[0] == 0, intra
    if name == 'h264_intra_after_lead_in.ts':
        assert intra[0] == 9 and all(i in sps for i in intra), (intra, sps)
    if name == 'h264_intra_before_recovery_point.ts':
        assert not idr and intra[0] == 9 and min(counts) == 23 and counts[23] == [0], counts
        assert all(i in sps for i in intra), (intra, sps)
    if name == 'h264_parameter_sets_in_lead_in.ts':
        assert not idr and sps == [0] and counts[9] == [0] and intra[0] == 9, (sps, counts)
    if name == 'h264_open_gop.mp4':
        assert not sps and H264_PPS not in sum(types, []), 'in-band SPS or PPS'
        assert extradata[:1] == b'\1', 'no avcC extradata'
    if name == 'h264_open_gop_then_idr.avi':
        assert idr == [3] and counts[0] == [0] and slices[0] == SLICE_I, (idr, counts)
    if name == 'h264_mid_gop.avi':
        assert idr[0] == 2, idr
    if name == 'h264_gdr_then_idr.ts':
        assert idr == [63], idr
        gdr = sorted(i for i in counts if i < 63)
        assert gdr == [19, 42, 60], gdr
        assert all(counts[i] == [9] and slices[i] == SLICE_P for i in gdr), 'GDR: count 9, P'
        assert intra == [63], f'{name}: I-pictures {intra}'
    recovery = ', '.join(f'{i}: {c}' for i, c in sorted(counts.items()))
    return f'IDR {idr}, I-pictures {intra[:4]}, SPS {sps[:4]}, recovery points {{{recovery}}}'


def check(out_dir, tmp_dir):
    """Checks the clips: the packets, the pictures, and the frames that PyAV decodes"""
    path = lambda name: os.path.join(  # noqa: E731
        tmp_dir if name.startswith('tmp/') else out_dir, name.removeprefix('tmp/')
    )
    for name, (packets, frames, decoded, reference) in EXPECTED.items():
        rows, _, codec, extradata = packets_of(path(name))
        assert len(rows) == packets, f'{name}: {len(rows)} packets, {packets} wanted'
        pictures = check_stream(name, rows, codec, extradata)
        own = decode_yuv(path(name))
        if decoded is not None:
            assert len(own) == decoded, f'{name}: PyAV decodes {len(own)} frames, {decoded} wanted'
        else:
            assert len(own) > frames, f'{name}: PyAV decodes {len(own)} frames'
        if reference is not None:
            ref = decode_yuv(path(reference))
            assert len(ref) == frames, f'{reference}: PyAV decodes {len(ref)}, {frames} wanted'
            if own:
                same = all((a == b).all() for a, b in zip(own[-frames:], ref))
                assert same, f'{name}: the last {frames} frames differ from those of {reference}'
            else:
                # no frames to compare: the slices of the reference end the clip
                ref_rows, _, _, _ = packets_of(path(reference))
                assert slices_of(rows[-len(ref_rows) :]) == slices_of(ref_rows), name
        print(
            f'{name}: {codec}, {packets} packets, {frames} frames from the start '
            f'(PyAV: {len(own)}{", the last as " + reference if reference and own else ""}); '
            f'{pictures}'
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument(
        '--video-dir', default=os.path.join(HERE, '..'), help='the db/video directory'
    )
    parser.add_argument('--out-dir', default=HERE, help='output directory (default: this one)')
    args = parser.parse_args()
    os.makedirs(args.out_dir, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp_dir:
        generate(args.video_dir, args.out_dir, tmp_dir)
        check(args.out_dir, tmp_dir)


if __name__ == '__main__':
    main()
