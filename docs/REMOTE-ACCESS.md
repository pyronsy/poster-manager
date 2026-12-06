# Reaching Poster Manager from outside your network

These steps are for an Ubuntu machine running the app in Docker. Pick **one** route.

> **Important: DuckDNS and Tailscale Funnel don't combine.**
> Tailscale Funnel only serves addresses ending in `.ts.net` (like `https://posters.tail1234.ts.net`). It cannot
> serve a `yourname.duckdns.org` address, because it can't get a certificate for a name it doesn't own.
> So you use **either** Funnel (Route A) **or** DuckDNS (Route B), not both together.

| | Route A: Tailscale Funnel | Route B: DuckDNS + Caddy |
|---|---|---|
| Router changes | None | Forward ports 80 and 443 |
| Works behind carrier-grade NAT | Yes | No |
| Address | `https://<machine>.<tailnet>.ts.net` | `https://<yourname>.duckdns.org` |
| HTTPS certificate | Automatic | Automatic (Caddy) |
| Extra software | Tailscale | DuckDNS update job and Caddy |
| Best for | Simplest and safest | When you want a name you chose |

If you're unsure, choose Route A.

---

## Before either route

1. Make sure the app works on the Ubuntu machine itself: `http://localhost:8010` (your compose file maps 8010 to the app).
2. Set a long random `SECRET_KEY` (optional, the app makes one itself) and turn on secure cookies. In your compose
   file or `.env`:

   ```yaml
   environment:
     COOKIE_SECURE: "1"      # the login cookie is only sent over HTTPS
   ```

   Then restart: `docker compose up -d`. With this on, signing in over plain `http://` no longer works,
   so only turn it on once HTTPS is working. Until then, reach the app on your own network at its normal address.
3. Use strong passwords for every account, especially admin and manager accounts.

---

## Route A: Tailscale Funnel

Funnel gives the app a public HTTPS address through Tailscale. Nothing is opened on your router.

1. **Create a Tailscale account** at <https://login.tailscale.com> (the free plan is enough).
2. **Install Tailscale on the Ubuntu machine:**
   ```bash
   curl -fsSL https://tailscale.com/install.sh | sh
   sudo tailscale up
   ```
   Open the link it prints and sign in.
3. **Turn on HTTPS and Funnel for your tailnet.** In the Tailscale admin console (<https://login.tailscale.com/admin>):
   - Open **DNS**, and under **HTTPS Certificates** choose **Enable HTTPS**.
   - Open **Access controls**. Funnel must be allowed for your machine. The admin console can add the needed
     `funnel` attribute for you, or run the command in the next step and follow the link it shows if it asks.
4. **Publish the app:**
   ```bash
   sudo tailscale funnel --bg 8010
   ```
   `8010` is the port your compose file publishes. Check it with `tailscale funnel status`. It shows your public
   address, something like `https://posters.tail1234.ts.net`.
5. **Open that address from a phone on mobile data** (not your Wi-Fi) to confirm it works from outside.
6. Turn on `COOKIE_SECURE` as described above and restart the app.

To stop sharing: `sudo tailscale funnel reset`.

Notes:
- Funnel keeps working after reboots when started with `--bg`. Tailscale itself starts automatically.
- Funnel has bandwidth limits that Tailscale doesn't publish. That is plenty for a small crew.
- Anyone on the internet who knows the address can reach the login page, so use strong passwords.
- Tailscale's plans and Funnel's availability can change. Check <https://tailscale.com/kb/1223/funnel> if a step differs.

If you'd rather keep the app completely private, skip Funnel and use plain Tailscale: install it on each
person's phone or computer and use `tailscale serve --bg 8010`. Only people you invite can reach it.

---

## Route B: DuckDNS + Caddy

This gives a name like `postercrew.duckdns.org`. It needs your router to forward ports, and it doesn't work if
your internet provider uses carrier-grade NAT. A quick check: compare the "WAN" or "Internet" IP in your router's
status page with what a "what is my IP" website shows. If they differ, use Route A.

### 1. Get a DuckDNS name
1. Sign in at <https://www.duckdns.org> and add a subdomain, for example `postercrew`.
2. Note your **token** (shown at the top of the page).

### 2. Keep the name pointed at your home IP
Create the update script:
```bash
mkdir -p ~/duckdns
cat > ~/duckdns/duck.sh <<'SCRIPT'
#!/bin/sh
echo url="https://www.duckdns.org/update?domains=postercrew&token=YOUR-TOKEN&ip=" | curl -k -o ~/duckdns/duck.log -K -
SCRIPT
chmod 700 ~/duckdns/duck.sh
~/duckdns/duck.sh && cat ~/duckdns/duck.log      # should print OK
```
Replace `postercrew` and `YOUR-TOKEN`. Then run it every 5 minutes with `crontab -e`:
```
*/5 * * * * ~/duckdns/duck.sh >/dev/null 2>&1
```

### 3. Forward ports on your router
Give the Ubuntu machine a fixed address on your network (a DHCP reservation in the router is easiest), then forward:
- external TCP **80** to the machine's port **80**
- external TCP **443** to the machine's port **443**

Do **not** forward port 8010. Caddy will be the only thing exposed.

### 4. Install Caddy
Follow the official Ubuntu steps at <https://caddyserver.com/docs/install#debian-ubuntu-raspbian>, then edit
`/etc/caddy/Caddyfile` so it contains only:
```
postercrew.duckdns.org {
    reverse_proxy localhost:8010
}
```
Apply it:
```bash
sudo systemctl reload caddy
```
Caddy gets and renews a free certificate by itself. This works once the name points at your home IP and ports 80
and 443 reach the machine.

### 5. Firewall
```bash
sudo ufw allow 22/tcp      # keep SSH access if you use it
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw enable
```
Docker publishes ports around `ufw`. To keep port 8010 off the outside, bind it to the machine only in your
compose file: use `"127.0.0.1:8010:8000"` in place of `"8010:8000"`, then `docker compose up -d`.

### 6. Test and turn on secure cookies
Open `https://postercrew.duckdns.org` from a phone on mobile data. When it loads with the padlock, set
`COOKIE_SECURE: "1"` and restart the app.

---

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| Works at home, not on mobile data (Route B) | Ports 80/443 aren't forwarded, or the ISP blocks them or uses carrier-grade NAT. |
| Caddy can't get a certificate | The DuckDNS name points at the wrong IP, or port 80 isn't reachable from outside. |
| Sign-in does nothing after setting `COOKIE_SECURE` | You're opening the site over `http://`. Use the `https://` address. |
| Funnel address not working | `tailscale funnel status` should list it. Re-run step 3: HTTPS and Funnel must both be enabled. |
| Address stops working after a power cut | Check the update cron job (Route B) and that Docker and Tailscale or Caddy start on boot. |

## Security notes

- The app currently has **no limit on repeated wrong passwords**. Once it is on the internet, someone could guess
  passwords. Use long passwords, and accounts lock after 3 wrong passwords (see the README), but there is no limit per address, so keep the site behind HTTPS.
- Back up the `config` and `data` folders regularly (copy both next to your compose file).
- Keep Ubuntu and Docker updated: `sudo apt update && sudo apt upgrade`.
