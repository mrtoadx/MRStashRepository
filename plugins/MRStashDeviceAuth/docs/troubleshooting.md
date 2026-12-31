# Troubleshooting

**Sidecar won't start**
```bash
docker exec -it stash python3 /root/.stash/plugins/MRStashDeviceAuth/MRStashDeviceAuth_sidecar.py
```
Watch for import errors — usually a missing pip package.

**Sidecar is off after a restart until someone opens Stash**

Set up [Start with Stash](../README.md#start-with-stash). If you have, look for `[MRStashDeviceAuth]`
lines in `docker logs stash`: a missing Python package or a plugin turned off in Stash is named there.
Errors after "Detached process launched" are in `sidecar.log`, next to the script.

**Port 9997 refused from headset**
- Confirm `- "9997:9997"` is in your compose `ports:`.
- Confirm the Pi's firewall allows TCP 9997 (`ufw allow 9997` if using ufw).
- Check the sidecar is actually running: `curl http://localhost:9997/health` from the Pi.

**"Scene not found" on /stream**
The sidecar queries Stash's GraphQL to resolve the stream URL. Make sure the
`server_connection` port in Stash's stdin JSON matches actual Stash port (9999).
Run the "Start Sidecar" task manually and check Docker logs:
```bash
docker logs stash --tail 50
```

**pairing.json location**
Written next to `MRStashDeviceAuth_sidecar.py` inside the container, which is
`/root/.stash/plugins/MRStashDeviceAuth/pairing.json` on the host volume — it
survives container restarts automatically.

---

Back to the [README](../README.md).
