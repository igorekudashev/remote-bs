"""Local-only gRPC capture for the SDK emulator. Never attach to a physical device."""
from contextlib import contextmanager, suppress
import mmap
import os
from pathlib import Path
import tempfile
import time

import grpc
import emulator_controller_pb2 as pb

SERVICE = "/android.emulation.control.EmulatorController/"
SOURCE = (1008, 2244)
PORT = 8431


def discovery(port=PORT, console=5582):
    directory = Path(os.environ["LOCALAPPDATA"]) / "Temp/avd/running"
    found = []
    for file in directory.glob("pid_*.ini"):
        try:
            values = dict(line.split("=", 1) for line in file.read_text(encoding="utf-8").splitlines() if "=" in line)
        except (OSError, UnicodeError):
            continue
        if values.get("port.serial") == str(console) and values.get("grpc.port") == str(port) and values.get("grpc.token"):
            found.append((directory, values["grpc.token"]))
    if len(found) != 1:
        raise RuntimeError("Missing or ambiguous private AVD gRPC endpoint")
    return found[0]


class Capture:
    def __init__(self):
        self.directory, token = discovery()
        self.md = (("authorization", "Bearer " + token),)
        self.channel = grpc.insecure_channel(
            "127.0.0.1:" + str(PORT),
            options=[("grpc.enable_http_proxy", 0), ("grpc.max_receive_message_length", 24 * 1024**2)])
        grpc.channel_ready_future(self.channel).result(timeout=6)

    def close(self):
        self.channel.close()

    def audio(self):
        call = self.channel.unary_stream(SERVICE+"streamAudio", request_serializer=pb.AudioFormat.SerializeToString,
                                         response_deserializer=pb.AudioPacket.FromString)
        req = pb.AudioFormat(samplingRate=48000, channels=pb.AudioFormat.Stereo, format=pb.AudioFormat.AUD_FMT_S16)
        return call(req, metadata=self.md)

    @contextmanager
    def video(self):
        call = self.channel.unary_stream(SERVICE+"streamScreenshot", request_serializer=pb.ImageFormat.SerializeToString,
                                         response_deserializer=pb.Image.FromString)
        size = SOURCE[0] * SOURCE[1] * 4
        fd, name = tempfile.mkstemp(suffix=".rgba", prefix="private-stream-", dir=self.directory)
        path = Path(name)
        try:
            with os.fdopen(fd, "w+b") as file:
                file.truncate(size)
                with mmap.mmap(file.fileno(), size) as mapping:
                    req = pb.ImageFormat(format=pb.ImageFormat.RGBA8888)
                    req.transport.channel = pb.ImageTransport.MMAP
                    req.transport.handle = path.as_uri()
                    frames = call(req, metadata=self.md)
                    try:
                        yield frames, mapping
                    finally:
                        frames.cancel()
        finally:
            for _ in range(25):
                try:
                    path.unlink(missing_ok=True)
                    break
                except PermissionError:
                    time.sleep(.04)
            else:
                print("Emulator still has an open frame file:", path, flush=True)
