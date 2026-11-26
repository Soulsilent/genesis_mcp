from __future__ import annotations

import os
import re
import socket
import sys

HOST = "127.0.0.1"
PORT = 56753
PREFIX = "@%#%@"
REPLY_COUNTS = {
    "PAUSE": 3,
    "MOUSE": 3,
    "COM": 2,
    "AUX": 2,
    "VOF": 0,
    "VON": 0,
    "SU_ON": 0,
    "SU_OFF": 0,
}


def serve() -> None:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((HOST, PORT))
        listener.listen(1)
        while True:
            connection, _ = listener.accept()
            with connection, connection.makefile("rwb") as stream:
                while line := stream.readline(65537):
                    if len(line) > 65536 or not line.endswith(b'\n') or b'\x00' in line:
                        break
                    if b'\r' in line[:-2] or (line.endswith(b'\r\n') is False and b'\r' in line):
                        break
                    try:
                        request = line.decode('utf-8', errors='strict').rstrip('\r\n')
                    except UnicodeDecodeError:
                        break
                    match = re.match(r'^@%#%@([A-Z_]+)(?: (.*))?$', request)
                    if not match:
                        break
                    command, argument = match.groups()
                    if command in ('CLOSEDOWN', 'GETENVIRONMENT', 'VOF', 'VON', 'SU_ON', 'SU_OFF') and argument is not None:
                        break
                    if command in ('COM', 'AUX') and (argument is None or not argument.strip()):
                        break
                    if command == 'MOUSE' and (argument is None or not re.fullmatch(r'[A-Za-z]{1,16}(?: .*)?', argument)):
                        break
                    if command == "CLOSEDOWN":
                        return
                    if command == "GETENVIRONMENT":
                        for key in ('JOB', 'STEP'):
                            value = os.environ.get(key)
                            if value is not None and not any(char in value for char in '\r\n\x00'):
                                stream.write(f"{key}={value}\n".encode("utf-8", errors="replace"))
                        stream.write(b"END\n")
                        stream.flush()
                        continue
                    if command not in REPLY_COUNTS:
                        stream.write(b"-1\nUnsupported socket command\n")
                        stream.flush()
                        continue
                    sys.stdout.write(request + "\n")
                    sys.stdout.flush()
                    for _ in range(REPLY_COUNTS[command]):
                        reply = input()
                        stream.write((reply + "\n").encode("utf-8", errors="replace"))
                        stream.flush()
    finally:
        listener.close()


if __name__ == "__main__":
    serve()
