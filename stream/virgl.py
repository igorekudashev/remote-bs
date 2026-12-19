"""Short-lived, private VirGL fence polling aid for the local WHPX guest."""
import asyncio
from contextlib import suppress
import hashlib
import json
import secrets
import subprocess

import guest
from sdk import LOCAL


def requested(link, scope):
    if not link or not link.active:
        return False
    if scope:
        return True
    return link.details and link.game.get("sf_period_hz", 0) > 210


async def close(child):
    child.stdin.close()
    try:
        await asyncio.wait_for(child.communicate(), 2)
    except (OSError, asyncio.TimeoutError):
        with suppress(ProcessLookupError):
            child.terminate()
        await child.wait()


async def supervise(host, period=1):
    """Keep ADB off the encoding path. Missing support must not end the stream."""
    if guest._target.get() != guest.WHPX_ENDPOINT or period not in (1, 2, 3, 4):
        raise ValueError("Expected the dedicated WHPX guest and a 1..4 ms period")
    port, serial = guest.WHPX_ENDPOINT
    binary = LOCAL/"stream/virgl_poll"
    path = "/data/local/tmp/virgl-" + secrets.token_hex(10)

    def record(state, **info):
        with (host.logdir/"virgl.jsonl").open("a", encoding="ascii") as output:
            output.write(json.dumps(dict(state=state, **info))+"\n")

    pushed = False
    try:
        digest = hashlib.sha256(binary.read_bytes()).hexdigest()
        await asyncio.to_thread(guest.adb, "push", binary, path, timeout=6)
        pushed = True
        actual = await asyncio.to_thread(guest.shell, "sha256sum "+path, timeout=4)
        if actual.split()[:1] != [digest]:
            raise RuntimeError("Unexpected VirGL helper digest")
        await asyncio.to_thread(guest.shell, "chmod 700 "+path, timeout=4)
        child = await asyncio.create_subprocess_exec(
            guest.ADB, "-P", str(port), "-s", serial, "shell", "-T", "-e", "none", "exec "+path,
            env=guest.environment(), creationflags=subprocess.CREATE_NO_WINDOW,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            if (await asyncio.wait_for(child.stdout.readline(), 5)).strip() != b"READY":
                raise RuntimeError("VirGL polling unavailable")
            record("ready", sha256=digest)
            last = None
            while not host.stop.is_set():
                link = host.link
                ms = period if requested(link, host.mode.scope) else 0
                if child.returncode is not None:
                    raise RuntimeError("VirGL polling stopped")
                child.stdin.write(str(ms).encode("ascii"))
                await asyncio.wait_for(child.stdin.drain(), 1)
                epoch = link.epoch if link else None
                if (epoch, ms) != last:
                    record("period", epoch=epoch, interval=link.interval if link else None, ms=ms)
                    last = (epoch, ms)
                await asyncio.sleep(.35)
        finally:
            await close(child)
        record("closed", code=child.returncode)
    except (OSError, RuntimeError, subprocess.SubprocessError, asyncio.TimeoutError) as error:
        print("VirGL polling disabled:", type(error).__name__, flush=True)
        with suppress(OSError):
            record("disabled", reason=type(error).__name__)
    finally:
        if pushed:
            with suppress(OSError, RuntimeError, subprocess.SubprocessError):
                await asyncio.to_thread(guest.shell, "rm -f "+path, timeout=4, check=False)
