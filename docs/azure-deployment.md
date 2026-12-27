# Running the sandbox on Azure

Since 7 Dec 2026 the trading sandbox (live runner, research analyst, Polymarket bettor and dashboard)
runs on a small Azure server instead of the laptop. The laptop kept going to sleep, which delayed
hourly bars by hours and made the 6-hourly research runs irregular. The server never sleeps.

**No, this was not deployed with GitHub Actions.** Everything was done by hand from the laptop with
two tools: the Azure CLI (`az`), to create the server, and `ssh`, to set it up and copy files over.
GitHub isn't involved at all: the code that's running didn't come from the repo, but from Docker
images built on the Mac. (Section 8 covers what automating it would look like.)

---

## 1. The big picture

```
 Your Mac                                         Azure, South Africa North
 ─────────                                        ─────────────────────────
 builds the Docker images  ── docker save ──ssh──▶  VM "tsandbox" (Ubuntu 24.04)
 holds the code + .env     ── rsync ────────ssh──▶   ~/trading_sandbox/
                                                     ├─ docker-compose.yml
 browser: 127.0.0.1:8765                             ├─ docker-compose.override.yml
     │                                               ├─ .env (API keys)
     └── SSH tunnel (port 22) ─────────────────────▶ ├─ data/     (market db, journal, ledgers)
                                                     └─ results/  (what the dashboard shows)
                                                     5 containers: live, live-claude,
                                                     research, polymarket, dashboard
```

The containers run exactly as they did on the laptop, with the same compose file, the same data
and the same API keys. Only the machine underneath has changed.

---

## 2. What exists in Azure

Everything lives in one **resource group** (a folder for Azure resources) called `tsandbox-za-rg`,
under the **Azure for Students** subscription (a university account: $100 credit, expires 4 Dec 2027).

| Resource | Name | What it is |
|---|---|---|
| Virtual machine | `tsandbox` | The server. Size **B2ats v2**: 2 AMD CPUs, ~1 GB RAM. Free for 750 h/month (one machine, all month) |
| Disk | `tsandbox_OsDisk_…` | 64 GB premium SSD, within the free allowance |
| Public IP | `<vm-ip>` | The server's internet address. Probably the only thing that costs anything: a few $/month, taken from the $100 credit, never your card |
| Network security group | `tsandbox-nsg` | The **firewall** (section 4) |
| Virtual network + NIC | `tsandbox…` | Plumbing Azure needs for any VM |

Portal: Resource groups › `tsandbox-za-rg`.
If the credit ever runs out, Azure switches the subscription off. It doesn't bill you.

---

## 3. How it was set up, step by step

**1. Sign in.** `az login` opened a browser and you signed in with your university account. The CLI had
been signed in to a different account before.

**2. Pick a region and size.** The student subscription has a policy that only allows five regions:
South Africa North, Spain Central, UAE North, Brazil South and India South Central. The free ARM machine
(B2pts v2, which would have matched the M1's chip) isn't offered in South Africa North or Spain
Central, so I used the free **AMD** one (B2ats v2) in **South Africa North**. It's close to you,
and it's not in the US, which matters because Binance blocks US addresses.

**3. Create the server.**
```bash
az group create -n tsandbox-za-rg -l southafricanorth
az network nsg create -g tsandbox-za-rg -n tsandbox-nsg
az network nsg rule create -g tsandbox-za-rg --nsg-name tsandbox-nsg -n ssh-from-my-ip \
  --priority 1000 --access Allow --protocol Tcp --direction Inbound \
  --source-address-prefixes <your home IP>/32 --destination-port-ranges 22
az vm create -g tsandbox-za-rg -n tsandbox --image Canonical:ubuntu-24_04-lts:server:latest \
  --size Standard_B2ats_v2 --admin-username azureuser --ssh-key-values ~/.ssh/id_ed25519.pub \
  --os-disk-size-gb 64 --storage-sku Premium_LRS --public-ip-sku Standard --nsg tsandbox-nsg
```
(A first attempt under the name `trading-sandbox-rg` ended up in a broken state and was deleted.)

**4. Log in with your SSH key.** The server only accepts your SSH key, not passwords. Your key has a
passphrase (the one you type for GitHub, since it's the same key), so you unlocked it once with
`ssh-add --apple-use-keychain ~/.ssh/id_ed25519`. Your Mac's SSH agent now holds it, which is how
`ssh` (and I) can connect without typing it again.

**5. Prepare the server.**
- Added a **2 GB swap file**. Swap is disk space used as overflow memory. The server only has
  887 MB of RAM and the stack needs more than that, so swap stops it running out of memory.
- Installed Docker and Docker Compose from Ubuntu's own packages, plus automatic security updates.

**6. Rebuild the images for the server's chip.** Your Mac is ARM and the server is AMD (x86),
so the images had to be rebuilt with `docker buildx build --platform linux/amd64`. I checked the
source first so the server runs *exactly* the same code as the laptop did:
- `trading-sandbox:running-nov16` (live, dashboard, Polymarket) = your last commit, 16 Nov.
  It's the image you tagged `before-written-fix`.
- `trading-sandbox:local` (research) = your current working copy, uncommitted changes included.

The images are built on the Mac and copied over, never built on the server, because building
the dashboard's frontend would run a 1 GB machine out of memory.

**7. Copy everything over.**
```bash
docker save <both images> | gzip | ssh azureuser@<vm-ip> 'gunzip | docker load'
rsync docker-compose.yml .env  → server
rsync data/ results/           → server   (first copy while the laptop was still running)
```
Plus one extra file on the server, `docker-compose.override.yml` (a copy is in
[`deploy/azure/`](../deploy/azure/docker-compose.override.yml)). It tells Compose to use those
prebuilt images and never try to build.

**8. Switch over.** Stopped the laptop stack (`docker compose stop`: stopped, *not* deleted), ran a
final `rsync` so the server had the very latest data, then `docker compose up -d` on the server.
The order matters: two copies running at once would write two different trade histories.

**9. Check it.** All 4 containers up, dashboard healthy, Binance (spot and futures) and Polymarket
reachable from the server, and the live runner replayed its history and caught up to the latest bar.

---

## 4. The firewall

The **network security group** `tsandbox-nsg` decides what internet traffic can reach the server.
It has a single "allow" rule:

| Rule | Allows | From | Port |
|---|---|---|---|
| `ssh-from-my-ip` | SSH | only your home IP | 22 |

Everything else is blocked, including SSH from any other IP and any web traffic. The dashboard
isn't reachable from the internet at all (it has no login, so that's deliberate).

**If you connect from somewhere else** (campus, a hotspot) or your home IP changes, SSH will just
time out. Update the rule's source IP in the portal under
`tsandbox-nsg` › Inbound security rules,
or run:
```bash
az network nsg rule update -g tsandbox-za-rg --nsg-name tsandbox-nsg -n ssh-from-my-ip \
  --source-address-prefixes $(curl -s https://api.ipify.org)/32
```

---

## 5. The tunnel (how you see the dashboard)

On the server the dashboard listens on `127.0.0.1:8765`. That address means "this machine only",
so nothing outside the server can reach it, and the firewall blocks it anyway.

An **SSH tunnel** borrows your SSH connection to carry the dashboard traffic:

```bash
ssh -N -L 8765:127.0.0.1:8765 azureuser@<vm-ip>
```

- `-L 8765:127.0.0.1:8765` means: "open port 8765 **on my Mac**; send anything that arrives there
  through SSH, and on the server deliver it to `127.0.0.1:8765`" (the dashboard).
- `-N` means don't open a shell, only forward.

So when you open http://127.0.0.1:8765 in your browser, the request goes Mac → encrypted SSH
(port 22, the one port the firewall allows) → server → dashboard, and the page comes back the same way.
To you it looks exactly like the old local dashboard.

- The terminal looks "stuck" while the tunnel is open. That's normal. Leave it open.
- Close it (Ctrl+C) and the dashboard stops loading, but **the bots keep running on the server**.
  The tunnel is only your window in.
- Next time, run the same command again.

---

## 5b. Tailscale (the dashboard from any of your devices)

The SSH tunnel only works from a machine with your SSH key, and only from your home IP. To reach the
dashboard from a phone or from anywhere else, the server is also on a **Tailscale** network
(a private, encrypted network between your own devices, free for personal use).

```bash
curl -fsSL https://tailscale.com/install.sh | sh   # on the server
sudo tailscale up                                  # prints a link; sign in to add the server
sudo tailscale serve --bg 8765                     # HTTPS on the tailnet → 127.0.0.1:8765
```

- `tailscale serve` gives the dashboard an HTTPS address of the form
  `https://tsandbox.<your-tailnet>.ts.net`, with a certificate Tailscale manages.
- It is **tailnet only**: only devices signed in to your Tailscale account can open it. It is not
  `tailscale funnel`, which would publish it to the whole internet. The dashboard has no login, so
  that matters.
- **No firewall change was needed.** Tailscale connects outward from the server, so the Azure NSG
  still only allows SSH from your home IP. The dashboard still listens on `127.0.0.1` only.
- To use it, install Tailscale on the device (Mac, iPhone), sign in to the same account and open
  the address. `tailscale serve status` on the server shows what is being served.
- To turn it off: `sudo tailscale serve --https=443 off`.

---

## 6. Day-to-day

```bash
ssh azureuser@<vm-ip>                       # log in
cd ~/trading_sandbox
docker compose ps                                   # are all 4 running?
docker compose logs -f --tail 50 live               # watch the live runner (Ctrl+C to leave)
docker stats --no-stream; free -m                   # memory and CPU
```

The containers restart on their own after a crash or a server reboot (`restart: unless-stopped`).

**Deploying new code** (e.g. after committing changes):
```bash
cd ~/Documents/portfolio/trading_sandbox
docker buildx build --platform linux/amd64 -t trading-sandbox:local --load .
docker save trading-sandbox:local | gzip | ssh azureuser@<vm-ip> 'gunzip | docker load'
ssh azureuser@<vm-ip> 'cd ~/trading_sandbox && docker compose up -d'
```
(Services pinned to another tag in `docker-compose.override.yml` won't pick it up until you change
them to `trading-sandbox:local` there.)

To update only the dashboard, build the image under its own tag, change the dashboard's `image:` line
in the override, and run `docker compose up -d --no-deps dashboard`. The other services keep running,
so no live history is replayed. Since 26 December 2026 the dashboard and Claude's paper accounts
(`live-claude`) run `trading-sandbox:claude-accounts`.

**Claude's paper accounts** ([claude-trial.md](claude-trial.md#claudes-paper-accounts)) run in their own service, so
starting or updating them (`docker compose up -d --no-deps live-claude`) never replays the sessions in `live`.

**Starting the Claude shadow trial** ([claude-trial.md](claude-trial.md)): deploy an image that has
`sandbox/research/trial.py` and copy the updated `docker-compose.yml` to the server. Then add
`ANTHROPIC_API_KEY=...` to the server's `~/trading_sandbox/.env` yourself, and run
`docker compose up -d --force-recreate research` so the container reads it. Only the `research`
service changes; the sessions in `live` don't read the shadow journal, so their history is untouched.

**Copying results back to the laptop:**
```bash
rsync -az azureuser@<vm-ip>:trading_sandbox/results/ ~/Documents/portfolio/trading_sandbox/results/
```

**Rolling back to the laptop:** stop the server first (`ssh … 'cd ~/trading_sandbox && docker compose stop'`),
copy `data/` and `results/` back with rsync, then `docker compose start` on the laptop.
Never run both at once.

**Pausing to save credit:** `az vm deallocate -g tsandbox-za-rg -n tsandbox` stops it,
and `az vm start …` brings it back. You shouldn't need to: the VM itself is free.

---

## 7. Known issues

- **Live is running the old 16 Nov code.** That version lets NewsTrader see a research call from when
  its run *started* rather than when it was *written*, so when the runner replays history (on every
  restart, including this move) it acts on some calls early. 7 of 62 journal entries are affected.
  After the move, NewsTrader showed +32.3% against +31.6% in the laptop's last log. The
  fix in `journal.py` and `news_trader.py` closes this. Switching live/dashboard/Polymarket to
  `trading-sandbox:local` deploys it, and the NewsTrader agents' numbers (in both the news and the
  stocks sessions) will then be recomputed honestly.
- **Memory is tight.** About 510 MB of RAM in use plus about 590 MB in swap. It works, but the free machine
  has no room for your other projects.
- **Student credit.** It runs out on 4 Dec 2027 or when the $100 is used up, whichever comes first.
  Renew it each year while you're a student.

---

## 8. If you want it automated later (GitHub Actions)

Possible, but it needs some care:
1. A workflow builds the amd64 image on every push to `main` and pushes it to a registry
   (GitHub Container Registry is free).
2. It then SSHes into the server and runs `docker compose pull && docker compose up -d`.

The catch is the firewall: it only lets *your* IP in, and GitHub's runners use thousands of IPs. You'd
need to open SSH wider (with a dedicated deploy key), have the server pull on a timer instead, or use
`az vm run-command` from the workflow with Azure credentials stored as GitHub secrets.
For a single hobby server, the manual commands in section 6 are simpler.
