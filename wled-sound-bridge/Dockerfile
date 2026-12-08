FROM python:3.12-slim-bookworm
# Pillow only to extract the poster palette (wheels exist for aarch64/amd64).
RUN pip install --no-cache-dir Pillow
COPY wled_sound_bridge.py nowplaying.py modes.py musicsrc.py animals.py videotl.py tone.py bedroom.py football.py autopilot.py /
COPY run.sh /run.sh
RUN chmod +x /run.sh
CMD ["/run.sh"]
