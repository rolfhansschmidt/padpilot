# PadPilot

A single persistent textarea shared across connected browsers over WebSockets.
Anyone who can reach the pad can read and edit it. The pad holds up to 2 MiB of
text.

Drop files of up to 100 MiB onto the textarea to upload them anonymously to
[TmpFiles.org](https://tmpfiles.org/api). The pad appends each public link on its
own line. The files expire after 48 hours.

## Run locally

With Python 3.11 or newer, run these commands from the repository root.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install .
STATE_FILE="$PWD/content.txt" .venv/bin/shared-pad
```

Open http://127.0.0.1:8097 in your browser. Set `PORT` to use a different local
port. The bundled systemd unit and `padpilot.nginx` example show how to deploy
the pad with its state in `/var/lib/shared-pad/content.txt`. Set `server_name`
in the nginx configuration to your own hostname.
