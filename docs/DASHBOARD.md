# Dashboard

A read-only page showing the paper account: equity over time, holdings, orders, alerts and the signal track record.

```bash
uvx --from "cryptointel-mcp[dashboard] @ git+https://github.com/Arshad-13/CryptoIntel-MCP" cryptointel-dashboard
```

It opens at http://localhost:8501 and refreshes every 15 seconds. It reads the same database as the MCP server, so if you
set `CRYPTOINTEL_DATA_DIR` for the server, set it here too.

Extra arguments go to Streamlit, for example `cryptointel-dashboard --server.port 9000`.
