# Fygaro MCP server

An unofficial [Model Context Protocol](https://modelcontextprotocol.io) server for the [Fygaro](https://fygaro.com) payment platform. It is not made or endorsed by Fygaro.

Lets Claude work with your Fygaro account.

| Tool | What it does |
|---|---|
| `create_payment_link` | Makes a signed Fygaro Link with a fixed amount, currency, reference and customer details. The customer can't change them. |
| `refund_payment` | Gives a full or partial refund for a transaction ID. Claude is told to confirm with you first. |
| `verify_webhook` | Checks whether a webhook payload really came from Fygaro. |

**Limits:** Fygaro's public API has no way to list transactions or balances, so this server can't do that. Signed (JWT) links need the **Pro plan or higher**.

## 1. Get your Fygaro credentials
In Fygaro, go to **Settings → API Credentials** and copy the **API key** and **secret**. Then copy the URL of a **variable-amount Fygaro Link**.

## 2a. Use it in Claude on the web or phone (remote connector)
Host it anywhere that runs Docker or Python, such as Render, Railway, Fly.io or a VPS. Set these environment variables:

```
FYGARO_API_KEY=...
FYGARO_API_SECRET=...
FYGARO_LINK_URL=https://www.fygaro.com/en/pb/<your-link-id>/
MCP_TRANSPORT=http
MCP_ACCESS_TOKEN=<long random string, e.g. output of: openssl rand -hex 24>
```

Then in Claude go to **Settings → Connectors → Add custom connector** and paste:

```
https://<your-host>/<MCP_ACCESS_TOKEN>/mcp
```

Treat that URL like a password. Anyone who has it can make links and issue refunds.

## 2b. Use it in Claude Desktop (local)
```
pip install -r requirements.txt
```
Add this to `claude_desktop_config.json`:
```json
{
  "mcpServers": {
    "fygaro": {
      "command": "python",
      "args": ["/full/path/to/server.py"],
      "env": {
        "FYGARO_API_KEY": "...",
        "FYGARO_API_SECRET": "...",
        "FYGARO_LINK_URL": "https://www.fygaro.com/en/pb/<your-link-id>/"
      }
    }
  }
}
```

## Try it
- "Make a Fygaro payment link for $45 USD, reference INV-1042, for jane@example.com."
- "Refund $10 of transaction 3f2a…"

## Notes
- Payment links expire after 24 hours by default. You can change this with `expires_in_minutes`.
- Fygaro hasn't published the exact webhook signature format. For production webhook checks, use Fygaro's official `fygaro-webhook` (PyPI) or `@fygaro/webhook` (npm) library.
- Test with a small amount first.

## License
MIT. See [LICENSE](LICENSE).
