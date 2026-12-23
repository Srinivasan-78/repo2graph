"""Run a command in a fresh network namespace with loopback up (no outside network).
Usage: unshare -rn python3 lo_exec.py CMD ARGS...   (proxy variables are dropped: there is no network to proxy)."""
import fcntl, os, socket, struct, sys

s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
flags = struct.unpack("16sh", fcntl.ioctl(s, 0x8913, struct.pack("16sh", b"lo", 0)))[1]
fcntl.ioctl(s, 0x8914, struct.pack("16sh", b"lo", flags | 1))
env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
os.execvpe(sys.argv[1], sys.argv[1:], env)
