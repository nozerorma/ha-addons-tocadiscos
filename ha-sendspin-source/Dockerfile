FROM python:3.12-slim-bookworm
# Pinned to upstream 7abd629a (main, 2026-12-04): has `sendspin source` and aiosendspin 12, which the MA 2.10.15 server (aiosendspin 11) accepts; the earlier pin (aiosendspin 10.2.2) sent the removed source@v1_support and MA logged "non-compliant client".
ARG SENDSPIN_REF=7abd629a35b5f147164e7585ed0f5846638cbce9
RUN apt-get update \
 && apt-get install -y --no-install-recommends git jq libportaudio2 libasound2 libasound2-plugins libpulse0 \
 && pip install --no-cache-dir "git+https://github.com/Sendspin/sendspin-python-cli@${SENDSPIN_REF}" \
 && apt-get purge -y git && apt-get autoremove -y && rm -rf /var/lib/apt/lists/*
# ALSA default -> PulseAudio, so PortAudio sees the host's default input
RUN printf 'pcm.!default { type pulse }\nctl.!default { type pulse }\n' > /etc/asound.conf
COPY run.sh /run.sh
RUN chmod +x /run.sh
CMD ["/run.sh"]
