FROM python:3.12-slim-bookworm
# Pinned to the upstream commit that added `sendspin source` (main, 2026-12-02; not in the 9.1.0 release yet).
ARG SENDSPIN_REF=f7a80a81c3b8fee4592d4a1e816ae194043aa0f3
RUN apt-get update \
 && apt-get install -y --no-install-recommends git jq libportaudio2 libasound2 libasound2-plugins libpulse0 \
 && pip install --no-cache-dir "git+https://github.com/Sendspin/sendspin-python-cli@${SENDSPIN_REF}" \
 && apt-get purge -y git && apt-get autoremove -y && rm -rf /var/lib/apt/lists/*
# ALSA default -> PulseAudio, so PortAudio sees the host's default input
RUN printf 'pcm.!default { type pulse }\nctl.!default { type pulse }\n' > /etc/asound.conf
COPY run.sh /run.sh
RUN chmod +x /run.sh
CMD ["/run.sh"]
