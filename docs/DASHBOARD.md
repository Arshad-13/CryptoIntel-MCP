# Dashboard

A read-only page showing the paper account: equity over time, holdings, orders, alerts and the trend track record. Hover over
a table to download it as a CSV file.

```bash
uvx --from "cryptointel[dashboard]" cryptointel-dashboard
```

It opens at http://localhost:8501 and refreshes every 15 seconds. It reads the same database as the MCP server, so if you
set `CRYPTOINTEL_DATA_DIR` for the server, set it here too.

Extra arguments go to Streamlit, for example `cryptointel-dashboard --server.port 9000`.
