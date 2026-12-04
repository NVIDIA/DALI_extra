H.264 and HEVC streams that start with pictures that no decoder can output, as they refer to
pictures that are not in the stream: a capture that starts in the middle of a GOP, a cut at an
open-GOP keyframe, an HEVC segment that starts at a CRA picture. A decoder that starts at the
beginning of such a stream outputs only the pictures from the first one that decoding can start
from (an IDR picture, an H.264 I-picture with a recovery point SEI message, an HEVC IRAP picture),
without the pictures that are shown before it and refer to the pictures before it.

The files are packets of ``../non_idr_keyframes/open_gop_h264.mp4`` (H.264, 128x96, 64 frames:
packet 0 is the only IDR picture; the I-pictures at the packets 10, 24, 35, 48 and 57 have a
recovery point SEI message with ``recovery_frame_cnt`` 0, and the two B-pictures after the one at
packet 10 are shown before it) or of ``../non_idr_keyframes/open_gop_hevc.mp4`` (HEVC, 256x192, 64
frames: packet 0 is the only IDR picture; CRA pictures with RASL pictures at the packets 10, 22, 33,
45 and 58), copied without re-encoding, unless noted. Packets are counted in decoding order from 0.
The MPEG-TS files have their timestamps moved so that the first dts is 0, and H.264 in Annex B with
the SPS and PPS before the first packet (the muxer adds them before IDR pictures only). Frame counts
are those of a decoder that starts at the beginning of the file; FFmpeg 7.1 (PyAV 14.1) outputs the
same unless noted.

Files:

- ``h264_no_intra.ts``: the packets 1-9 of open_gop_h264.mp4 without SEI: 9 P- and B-pictures, no
  IDR picture, no recovery point, no I-picture. No frames: nothing can be decoded.
- ``h264_mid_gop.avi``: ``../mpegts/test_1_mid_gop.ts`` in AVI, where the timestamps are in decoding
  order: 42 packets, the first two before the IDR picture at packet 2. 40 frames.
- ``hevc_cra.ts``: open_gop_hevc.mp4 from its packet 10, a CRA picture followed by two RASL
  pictures: 54 packets, 52 frames.
- ``hevc_mid_gop.ts``: open_gop_hevc.mp4 from its packet 1: 9 pictures before the CRA picture at
  packet 9, then its two RASL pictures: 63 packets, 52 frames, those of ``hevc_cra.ts`` (FFmpeg 7.1
  also outputs the 11 pictures before the CRA picture, with the pictures they refer to made up: 63).
- ``hevc_radl.ts``: the frames of open_gop_h264.mp4 re-encoded with x265 at 256x192 (an IDR_N_LP
  picture, then an IDR_W_RADL picture every 24 frames with two RADL pictures, which refer only to
  it, and B-frames), from its packet 1: 21 pictures before the IDR_W_RADL picture at packet 21. 63
  packets, 42 frames, the RADL pictures included (FFmpeg 7.1 also outputs the 21 before it: 63).
- ``h264_gdr_then_idr.ts``: the frames of open_gop_h264.mp4 re-encoded with x264 intra refresh
  (``intra-refresh=1:keyint=20``: an IDR picture, then no I-picture, and recovery point
  SEI messages with ``recovery_frame_cnt`` 9 on P-pictures: gradual decoding refresh) from its
  packet 1, then the whole re-encoded clip from its IDR picture: 127 packets, the IDR picture at
  packet 63, recovery points before it at the packets 19, 42 and 60. 64 frames, from the IDR
  picture (FFmpeg starts at the first recovery point and outputs 92).
- ``h264_open_gop_then_idr.avi``: the packets 10-12 of open_gop_h264.mp4 (the I-picture with a
  recovery point and its two leading pictures), then the whole clip from its IDR picture (packet 3),
  in AVI, where the timestamps are in decoding order: 67 packets, 65 frames. The picture order count
  starts over at the IDR picture, whose pictures are not leading pictures of the first one.
- ``h264_open_gop.ts``: open_gop_h264.mp4 from its packet 10: an I-picture with a recovery point,
  then two B-pictures shown before it: 54 packets, 52 frames.
- ``h264_no_recovery_point.ts``: h264_open_gop.ts without SEI: no IDR picture, no recovery point,
  54 packets. FFmpeg outputs no frames; a decoder that starts at the first I-picture outputs the 52
  frames of h264_open_gop.ts.
- ``h264_intra_after_lead_in.ts``: open_gop_h264.mp4 from its packet 1 without SEI, with the SPS and
  PPS before every I-picture: 9 P- and B-pictures, then the I-picture: 63 packets. FFmpeg outputs no
  frames; from the I-picture on, the 52 frames of h264_open_gop.ts.
- ``h264_intra_before_recovery_point.ts``: the same with the SEI of every I-picture but the first:
  the I-picture at packet 9 has no recovery point, the one at packet 23 has one. 63 packets, 40
  frames, from packet 23 on.
- ``h264_parameter_sets_in_lead_in.ts``: open_gop_h264.mp4 from its packet 1: the SPS and PPS only
  before the first packet, 9 P- and B-pictures, then the I-picture with a recovery point at packet
  9: 63 packets, 52 frames, those of h264_open_gop.ts.
- ``h264_open_gop.mp4``: open_gop_h264.mp4 from its packet 10, copied to MP4 as ``ffmpeg -c copy``
  cuts it, with the first pts moved to 0: the SPS and PPS are only in the avcC extradata, which
  FFmpeg's h264_mp4toannexb filter adds before IDR pictures only. 54 packets, 52 frames, those of
  h264_open_gop.ts.

``../mpegts/test_1_mid_gop.ts`` (42 packets, the IDR picture at packet 2, 40 frames) is the MPEG-TS
case of a capture that starts in the middle of a GOP.

``generate.py`` writes all of them and checks them: the number of packets; the IDR, IRAP, RASL and
RADL pictures, the first slice types, the parameter sets and the ``recovery_frame_cnt`` of the
recovery points that each file needs; and the frames that FFmpeg decodes (their number, and that the
last of them are the frames of the file or re-encoded clip named above). It needs Python 3 and PyAV
14 or newer with libx264 and libx265 (``pip install "av>=14"``; the PyPI wheels have both), and the
real source clips, not Git LFS pointers. The files were written with PyAV 14.1 (FFmpeg 7.1), the
encoders with one thread, so that a run writes the same files every time; other versions of x264 and
x265 may write different but equivalent ``h264_gdr_then_idr.ts`` and ``hevc_radl.ts``:

.. code-block:: bash

  python3 generate.py
  # or, with the source files somewhere else:
  python3 generate.py --video-dir /path/to/db/video
