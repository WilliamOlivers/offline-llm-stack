# Offline installation

One Ubuntu LTS PC with an NVIDIA GPU, no internet, one user. Everything comes from the USB disk.

```
browser on the PC --> app (127.0.0.1:8080) --> llama.cpp on the GPU
                        |
                        +--> SQLite, exported files, audit log (Docker volume)
```

## 1. On the offline PC: check the driver

Run `nvidia-smi`. If it shows the GPU, go to step 2.

Otherwise, either reinstall Ubuntu with "Install third-party software" ticked, or write down the output of `uname -r`
to include the driver in the bundle.

## 2. On a connected machine: build the bundle

Needs Docker running, `git`, `python3`, `curl` and about 50 GB of free disk. macOS and Linux both work.

```
make usb                                    # the PC already has the driver
make usb TARGET_KERNEL=<output of uname -r> # to include the driver
```

Write down the **fingerprint** printed at the end, and carry it separately from the disk. Copy the folder
`dist/offline-llm-usb` onto a disk formatted as **exFAT or ext4** (FAT32 cannot hold the model).

## 3. On the offline PC: install

From the folder on the USB disk:

```
sha256sum SHA256SUMS                                      # must equal the fingerprint you wrote down
grep ' ./install.sh$' SHA256SUMS | sha256sum --check      # must say OK
sudo bash install.sh --demo                               # without --demo: no sample data
```

If the fingerprint differs, stop: the files are not the ones you built.
If the script installs the driver, restart the PC and run it again.

Then open <http://127.0.0.1:8080> and ask "Quel est le statut du moyen A-001 ?".

## Everyday use

The stack starts with the PC. The files are in `/opt/offline-llm`.

| To | Run |
|---|---|
| Check everything | `sudo bash /opt/offline-llm/verify.sh` |
| Load real data | `sudo bash /opt/offline-llm/load-data.sh FOLDER "Dataset name"` (`assets.csv`, `incidents.csv`, `fmea.xlsx`) |
| See the logs | `cd /opt/offline-llm && sudo docker compose logs --tail 100` |
| Stop / start | `cd /opt/offline-llm && sudo docker compose stop` / `start` |
| Update | Build a new bundle, then step 3 again. The data is kept. |
| Back up the data | Stop, then `sudo tar -czf backup.tgz -C /var/lib/docker/volumes/offline-llm_appdata _data`, then start |
| Remove, keeping the data | `cd /opt/offline-llm && sudo docker compose down` (adding `-v` **deletes the data**) |

To change the model, edit `versions.env` and rebuild the bundle.

## Security

| Measure | How |
|---|---|
| Not reachable from the network | Port published on 127.0.0.1 only |
| Containers cannot reach other networks | Model server on an internal network; no address translation for the app |
| Limited containers | Unprivileged users, read-only file system, no Linux capabilities |
| Known content | Images, model and Python packages pinned by checksum; the fingerprint detects a changed disk |

Limits to know:

- **There is no login.** Anyone with a session on the PC can use the app and delete datasets. Before opening it to
  other PCs, add a login and HTTPS.
- Data is not encrypted by the app. Use Ubuntu's full-disk encryption.
- The audit log records tool calls and data changes, not who made them.
- Security updates only arrive with a new bundle.
