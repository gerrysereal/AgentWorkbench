FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    NUCLEI_TEMPLATES_DIR=/opt/nuclei-templates

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    git \
    && rm -rf /var/lib/apt/lists/*

# Install Gitleaks & Trivy (arch-aware via Python)
RUN python3 -c "import io, json, os, platform, tarfile, urllib.request; \
arch = 'arm64' if platform.machine() in ('aarch64', 'arm64') else 'x64'; \
gl_arch = 'arm64' if arch == 'arm64' else 'x64'; \
rel_gl = json.loads(urllib.request.urlopen(urllib.request.Request('https://api.github.com/repos/gitleaks/gitleaks/releases/latest', headers={'User-Agent': 'agent-platform'}), timeout=30).read().decode()); \
url_gl = next(a['browser_download_url'] for a in rel_gl['assets'] if a['name'].endswith(f'linux_{gl_arch}.tar.gz')); \
tf_gl = tarfile.open(fileobj=io.BytesIO(urllib.request.urlopen(urllib.request.Request(url_gl, headers={'User-Agent': 'agent-platform'}), timeout=60).read()), mode='r:gz'); \
member_gl = next(m for m in tf_gl.getmembers() if m.name.endswith('/gitleaks') or m.name == 'gitleaks'); \
open('/usr/local/bin/gitleaks', 'wb').write(tf_gl.extractfile(member_gl).read()); \
os.chmod('/usr/local/bin/gitleaks', 0o755); \
tv_arch = 'ARM64' if arch == 'arm64' else '64bit'; \
rel_tv = json.loads(urllib.request.urlopen(urllib.request.Request('https://api.github.com/repos/aquasecurity/trivy/releases/latest', headers={'User-Agent': 'agent-platform'}), timeout=30).read().decode()); \
url_tv = next(a['browser_download_url'] for a in rel_tv['assets'] if f'Linux-{tv_arch}.tar.gz' in a['name'] and not a['name'].endswith('.sbom')); \
tf_tv = tarfile.open(fileobj=io.BytesIO(urllib.request.urlopen(urllib.request.Request(url_tv, headers={'User-Agent': 'agent-platform'}), timeout=90).read()), mode='r:gz'); \
member_tv = next(m for m in tf_tv.getmembers() if m.name.endswith('/trivy') or m.name == 'trivy'); \
open('/usr/local/bin/trivy', 'wb').write(tf_tv.extractfile(member_tv).read()); \
os.chmod('/usr/local/bin/trivy', 0o755)"

# Install Nuclei + templates
RUN python3 -c "import io, json, os, platform, urllib.request, zipfile; \
arch = 'arm64' if platform.machine() in ('aarch64', 'arm64') else 'amd64'; \
rel = json.loads(urllib.request.urlopen(urllib.request.Request('https://api.github.com/repos/projectdiscovery/nuclei/releases/latest', headers={'User-Agent': 'agent-platform'}), timeout=30).read().decode()); \
url = next(a['browser_download_url'] for a in rel['assets'] if a['name'].endswith(f'_linux_{arch}.zip')); \
data = urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'agent-platform'}), timeout=90).read(); \
zf = zipfile.ZipFile(io.BytesIO(data)); \
open('/usr/local/bin/nuclei', 'wb').write(zf.read('nuclei')); \
os.chmod('/usr/local/bin/nuclei', 0o755)" && \
    /usr/local/bin/nuclei -ut -ud /opt/nuclei-templates -silent || true

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir --default-timeout=120 --retries=5 -r /app/requirements.txt "fastembed>=0.3.6"

COPY . /app

EXPOSE 8001
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8001"]
