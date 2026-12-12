# AlgoDesk — Google Cloud Free Tier Deployment Guide

This project includes pre-tuned safe & fast execution configurations for both **Google Cloud Compute Engine Free Tier (`e2-micro` VM)** and **Google Cloud Run Free Tier**.

---

## Option A (Recommended for Live Auto-Trading): Google Cloud Free Tier VM (`e2-micro`)

Why VM over serverless for F&O trading:
- **Stays awake 24/7** during NSE/BSE hours (`09:15–15:30 IST`) with zero cold starts.
- **Persistent SQLite WAL database** on local disk (`/var/lib/algodesk/gammadesk.db`) for sub-millisecond reads/writes and automated daily backups at `16:15 IST`.
- **Optional Static IP** for Indian broker API whitelisting (Dhan / Zerodha / Angel One).

### 1. Create the Free Tier VM in Google Cloud Console
1. Go to **Compute Engine -> VM instances -> Create Instance**.
2. Choose an Always-Free region: `us-central1`, `us-west1`, or `us-east1` (or `asia-south1` Mumbai for lowest Indian broker ping—billed at standard micro rate).
3. **Machine type**: `e2-micro` (2 vCPU shared, 1 GB RAM).
4. **Boot disk**: **Ubuntu 24.04 LTS** or **Debian 12**, **30 GB Standard persistent disk** (within 30 GB/month Free Tier).
5. **Firewall**: Check **Allow HTTP traffic** and **Allow HTTPS traffic**.

### 2. Upload Code & Run One-Command Setup
SSH into the VM, copy this project folder, and run:
```bash
sudo bash deploy/gcp-free-tier-setup.sh
```
This automatically configures:
- **2 GB swap** (`vm.swappiness=10`) so 1 GB RAM never runs out of memory.
- **Node.js 22 + Python 3 + production `vite build`**.
- **Systemd service (`algodesk.service`)** with `MemoryMax=820M` and auto-restart on crash/reboot.
- **Caddy reverse proxy** (`deploy/Caddyfile`) with zero-lag SSE streaming (`flush_interval -1`) and automatic HTTPS when you replace `:80` with your domain name.
- **UFW Firewall** allowing only ports `22`, `80`, and `443` (Node & Python bind strictly to `127.0.0.1`).

### 3. Verify & Manage
```bash
sudo systemctl status algodesk
sudo journalctl -u algodesk -f
```
Open `http://<YOUR_VM_EXTERNAL_IP>` from any phone or laptop. (For HTTPS without a domain, you can map a free subdomain via DuckDNS/Cloudflare to your VM IP and replace `:80` in `/etc/caddy/Caddyfile` with `yourname.duckdns.org`, then run `sudo systemctl reload caddy`.)

### 4. Updating Your Live SSH Server Later
Upload your new downloaded `.zip` via SSH-in-browser **UPLOAD FILE** (or `git pull` if using GitHub), then run:
```bash
cd ~ && rm -rf ~/algodesk && mkdir -p ~/algodesk && unzip -oq "$(ls -t ~/*.zip | head -n 1)" -d ~/algodesk
cd ~/algodesk && sudo bash deploy/gcp-free-tier-setup.sh
```
Your SQLite trading database in `/var/lib/algodesk/gammadesk.db` is preserved automatically during updates.

---

## Option B: Google Cloud Run Free Tier (`asia-south1` Mumbai)

Best if you want zero server maintenance and lowest latency to Indian brokers (note: set `--min-instances=1` during market hours if running background auto-scans):

```bash
gcloud run deploy algodesk \
  --source . \
  --region asia-south1 \
  --memory 1Gi \
  --cpu 1 \
  --allow-unauthenticated
```
(Uses the included `Dockerfile` on port `8080` with `/api/health` checks.)
