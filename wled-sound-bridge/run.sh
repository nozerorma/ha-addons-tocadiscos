#!/bin/sh
# Reads the add-on options and starts the bridge (python builds argv, so the gate may contain spaces).
set -eu
exec python3 - <<'EOF'
import json, os
o = json.load(open("/data/options.json"))
argv = ["python3", "-u", "/wled_sound_bridge.py", "render",
        "--host", o["host"], "--source", o["source"], "--gate", o["gate"],
        "--attack", str(o["attack"]), "--decay", str(o["decay"]),
        "--softness", str(o["softness"]), "--floor", str(o["floor"]),
        "--min-peak", str(o["min_peak"]), "--curve", str(o["curve"]), "--boost", str(o["boost"]),
        "--peak-decay", str(o["peak_decay"]), "--genre-weight", str(o["genre_weight"]),
        "--football-calendars", o["football_calendars"], "--football-boolean", o["football_boolean"],
        "--football-apps", o["football_apps"], "--phase-entity", o["phase_entity"], "--tone-cache", "/data/tele_presets.json",
        "--now-playing", o["now_playing"], "--np-package", o["np_package"], "--np-foreground", o["np_foreground"],
        "--bedroom-host", o["bedroom_host"], "--bedroom-gate", o["bedroom_gate"],
        "--bedroom-cols", str(o["bedroom_cols"]), "--bedroom-rows", str(o["bedroom_rows"]), "--bedroom-hidden", str(o["bedroom_hidden"]),
        "--np-interval", str(o["np_interval"]), "--cache", "/data/palette_cache.json",
        "--mode-entity", o["mode_entity"], "--fire-bri", str(o["fire_bri"]), "--fire-speed", str(o["fire_speed"]), "--music-bri", str(o["music_bri"]),
        "--animals-host", o["animals_host"], "--animals-playlist", o["animals_playlist"],
        "--animals-cache", "/data/animals_presets.json",
        "--animals-video", o["animals_video"], "--animals-video-url", o["animals_video_url"],
        "--animals-bri", str(o["animals_bri"]), "--video-sat", str(o["video_sat"]), "--video-gain", str(o["video_gain"]),
        "--video-gamma", str(o["video_gamma"]), "--vinyl-lag", str(o["vinyl_lag"]),
        "--off-grace", str(o["off_grace"]), "--night-only", str(int(o["night_only"]))]
os.execvp(argv[0], argv)
EOF
