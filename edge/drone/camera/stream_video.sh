#!/usr/bin/env bash

# Safety settings:
# -e           if a command fails the script stops with an error code
# -u           using a variable that was never set stops the script
# -o pipefail  a pipe fails if any part of it fails print_progress()
set -euo pipefail

VIDEO="$1"
BITRATE="$2"
RTSP_PORT=8322  # MediaMTX's RTSPS port (encrypted RTSP)

# MediaMTX asks the Core whether this drone may publish (user = DRONE_ID, password = MEDIA_CREDENTIAL)
# Both come from camera_control.py, which reads them from the credential fly_mission.py writes
# after the SENTINEL handshake; the credential is derived from the session key, never the key itself
# Inside RTSPS, so they travel encrypted and only to a server with the SENTINEL CA's certificate
# A UUID and hex, so they need no escaping in the URL
STREAM_URL="rtsps://$DRONE_ID:$MEDIA_CREDENTIAL@$GROUND_HOST:$RTSP_PORT/$STREAM_KEY"

# Short start message, e.g. "Streaming zenmuse.mp4 at 4M to host.docker.internal:8322/d7f3a91c (MediaMTX, RTSPS)"
# Never prints STREAM_URL, which contains the credential
echo "Streaming $(basename "$VIDEO") at $BITRATE to $GROUND_HOST:$RTSP_PORT/$STREAM_KEY (MediaMTX, RTSPS)"

# Turns ffmpeg's progress reports into one short log line each
print_progress() {
    awk -F= '
        { gsub(/ /, "", $2); value[$1] = $2 }   # remember each key=value (spaces removed)
        $1 == "progress" {                      # end of one report: print the summary
            printf "time=%s frame=%s fps=%s dropped=%s duplicated=%s speed=%s\n",
                substr(value["out_time"], 1, 8), value["frame"], value["fps"],
                value["drop_frames"], value["dup_frames"], value["speed"]
            fflush()
        }'
}

# -re                      read at native speed, like a live camera
# -map 0:v:0               send only the first video track (no audio)
# -r 30                    constant 30 FPS like a real drone camera (zenmuse.mp4 has a variable frame rate;
#                          without this, ffmpeg would pad it to 120 FPS)
# -tune zerolatency        no B-frames / lookahead, as on-drone encoders do
# -g 30 -sc_threshold 0    a keyframe every ~1 s, so a new reader (e.g. a restarted AI container)
#                          can start decoding quickly, and the stream recovers quickly after errors
# -maxrate/-bufsize        cap the bitrate like a radio link would
# -rtsp_transport tcp      send the video over TCP; MediaMTX only accepts TCP (rtspTransports in mediamtx.yml)
# -tls_verify 1            check the media server's certificate; ffmpeg 8.0 does not by default
# -ca_file …               only accept a certificate signed by the SENTINEL CA (mounted in compose.yml)
# -f rtsp                  publish the stream to the RTSP server at STREAM_URL
# -nostats                 no overwriting progress line (see print_progress above)
# -progress pipe:1         write progress reports to stdout, which goes to print_progress
# -stats_period 5          one progress report every 5 seconds
#
# Warnings and errors still go to stderr, straight into the log
# If ffmpeg fails, "set -o pipefail" makes the whole pipe fail, so the script exits with an
# error and camera_control.py starts it again after 2 seconds while the drone is armed
ffmpeg -hide_banner -loglevel warning -nostats -progress pipe:1 -stats_period 5 \
    -re -i "$VIDEO" \
    -map 0:v:0 -r 30 \
    -c:v libx264 -preset veryfast -tune zerolatency -pix_fmt yuv420p \
    -b:v "$BITRATE" -maxrate "$BITRATE" -bufsize "$BITRATE" \
    -g 30 -keyint_min 30 -sc_threshold 0 \
    -rtsp_transport tcp \
    -tls_verify 1 -ca_file /certs/ca_certificate.pem \
    -f rtsp "$STREAM_URL" \
    | print_progress
