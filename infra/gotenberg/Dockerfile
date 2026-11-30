# Gotenberg for DOCX -> PDF (LibreOffice route only), pinned, with the metric-compatible
# fonts our templates use: Liberation (Arial/Times/Courier), Carlito (Calibri),
# Caladea (Cambria). The base image ships them today; installing them here keeps them if
# it ever stops. TODO(VIIT) #29: check the fonts VIIT's real templates use and add them.
FROM gotenberg/gotenberg:8.40.0

USER root
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      fonts-liberation fonts-crosextra-carlito fonts-crosextra-caladea \
 && fc-cache -f \
 && rm -rf /var/lib/apt/lists/*
USER gotenberg

# Hardening (see docs/documents.md):
# - basic auth (GOTENBERG_API_BASIC_AUTH_USERNAME / _PASSWORD from the environment);
# - only the LibreOffice route: Chromium and PDF-engine routes, webhooks and
#   "download from" URLs are disabled;
# - should any URL fetch remain (e.g. a linked image inside a document), private and
#   loopback addresses are refused.
CMD ["gotenberg", \
     "--api-enable-basic-auth", \
     "--api-disable-download-from", \
     "--api-download-from-deny-private-ips", \
     "--chromium-disable-routes", \
     "--chromium-deny-private-ips", \
     "--pdfengines-disable-routes", \
     "--webhook-disable", \
     "--webhook-deny-private-ips", \
     "--libreoffice-deny-private-ips", \
     "--prometheus-disable-collect", \
     "--log-level=warn"]
