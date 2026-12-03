FROM python:3.12-slim-bookworm
# Stdlib only: no pip packages needed.
COPY wled_sound_bridge.py /wled_sound_bridge.py
COPY run.sh /run.sh
RUN chmod +x /run.sh
CMD ["/run.sh"]
