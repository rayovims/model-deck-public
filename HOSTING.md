# Hosting the web client

The web client is one Node process in a container. It keeps sign-in links,
sessions and rate limits in a small SQLite file, and passes everything else to
the server on the head. Losing that file only signs the owner out.

## Run it

You need Docker, a hostname with HTTPS in front of the container, and the
server's owner API reachable from it (section 10 of
[AGENT-SETUP.md](AGENT-SETUP.md)).

```sh
cp .env.example .env && chmod 600 .env   # then fill it in
docker compose up -d --build
docker compose ps                         # healthy within half a minute
```

`.env` needs the owner email, the HTTPS origin, the bridge URL and key, and one
sign-in method ([AUTH.md](AUTH.md)). It may also hold `BIND_ADDRESS` and
`HOST_PORT`; the container listens on `127.0.0.1:3000` unless they say otherwise.

Point a reverse proxy or a tunnel at that port. It must send
`X-Forwarded-Proto: https`, as Caddy and Cloudflare Tunnel do. Do not publish the
port itself: the app trusts the proxy's word for the protocol. Sign-in limits count
per visitor behind Cloudflare; behind another proxy all visitors share one limit.

If the web client runs on the head, use host networking or an address the
container can reach for `MODEL_DECK_BRIDGE_URL`; inside a container, `127.0.0.1`
is the container.

## Check it

| Check | Expected |
| --- | --- |
| `curl -s -o /dev/null -w '%{http_code}\n' https://deck.example.com/api/deck/state` | `401` |
| Open the site signed out | The sign-in page with the methods you set up |
| Sign in as the owner | The fleet |

When you move it to another hostname, change `MODEL_DECK_ORIGIN` and restart the
container, or every action is refused.

## Update it

```sh
git pull && docker compose up -d --build
```
