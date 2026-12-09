# Put it on an Oracle Cloud free server

Goal: the page live at `https://fixai.amaankhan.site`.

## 1. Create the server (Oracle Cloud console)

1. Compute → Instances → **Create instance**.
2. Image: **Ubuntu 24.04**. Shape: **VM.Standard.A1.Flex** (Ampere), 1 CPU, 6 GB memory.
   If Ampere is out of capacity, use **VM.Standard.E2.1.Micro**.
3. Networking: keep "Assign a public IPv4 address" on.
4. SSH keys: **Generate a key pair** and download the private key.
5. Create. Copy the **public IP address**.

## 2. Open ports 80 and 443 (Oracle Cloud console)

1. Open the instance → its **Subnet** → its **Security List**.
2. Add two **Ingress Rules**: source `0.0.0.0/0`, TCP, destination port `80`; same again for `443`.

## 3. Point the domain at the server

At the DNS provider for `amaankhan.site`, add:

| Type | Name    | Value            |
|------|---------|------------------|
| A    | `fixai` | the public IP    |

## 4. Install and start (on the server)

```bash
ssh -i <private-key-file> ubuntu@<public IP>

git clone https://github.com/Amaan2210/reserve-studies.git && cd reserve-studies
bash deploy/server-setup.sh          # installs Docker, opens the server firewall
exit                                 # log out and back in once

ssh -i <private-key-file> ubuntu@<public IP>
cd reserve-studies
printf 'SITE_DOMAIN=fixai.amaankhan.site\nHOSTED_ON=oracle\nREPO_URL=https://github.com/Amaan2210/reserve-studies\nPOSTGRES_PASSWORD=%s\nAPP_DB_PASSWORD=%s\n' "$(openssl rand -hex 16)" "$(openssl rand -hex 16)" > .env
read -rsp 'Anthropic API key (for uploads): ' KEY && echo "ANTHROPIC_API_KEY=$KEY" >> .env && unset KEY
chmod 600 .env
docker compose --profile web up -d --build
```

The HTTPS certificate is issued automatically within a minute of the DNS record working.

## 5. Check

```bash
curl -s https://fixai.amaankhan.site/healthz     # {"ok":true,"studies":8}
```

## Update later

```bash
git pull && docker compose --profile web up -d --build
```

## On a server that already runs Caddy

The live copy has the server to itself and follows the steps above.
If the server already runs Caddy for another site, do not start a second one.
Leave out `--profile web`, and instead:

1. Add `docker-compose.override.yml` on the server, so the app joins the other site's Docker network:

   ```yaml
   services:
     app:
       networks:
         default:
         shared:
           aliases: [reserves]
   networks:
     shared:
       external: true
       name: <the other site's Docker network>
   ```

2. Start it: `docker compose up -d --build`
3. Add a site to the existing Caddyfile and reload Caddy:

   ```
   fixai.amaankhan.site {
   	encode gzip
   	reverse_proxy reserves:8000
   }
   ```

Update later with `git pull && docker compose up -d --build`.
