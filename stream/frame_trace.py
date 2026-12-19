"""Pair timings by frame sequence. All fields are durations in microseconds."""
import json
import struct


HEADER = struct.Struct("!II")
ROW = struct.Struct("!5i")
MAX_BYTES = HEADER.size + 256 * ROW.size
COLUMNS = ("capture_gap", "encode", "publish_delay", "send_gap", "ack",
           "receive_gap", "input_wait", "decode", "submit_gap", "callback_gap")


def duration(start, end):
    return max(0, round((end-start)*1e6)) if start is not None else 0


class FrameTrace:
    def __init__(self):
        self.ring = [None] * 512
        self.prev_capture = self.prev_send = None
        self.latest = self.report = 0

    def publish(self, seq, capture, encode_ms, sent):
        self.ring[seq % 512] = [seq, duration(self.prev_capture,capture), round(encode_ms*1000),
                                duration(capture+encode_ms/1000,sent), duration(self.prev_send,sent), -1]
        self.prev_capture, self.prev_send = capture, sent

    def ack(self, seq, ms):
        item = self.ring[seq % 512]
        if item and item[0] == seq:
            item[5] = round(ms*1000)

    def pair(self, packet, response, sequence):
        if (not HEADER.size < len(packet) <= MAX_BYTES or
                (len(packet)-HEADER.size) % ROW.size):
            raise ValueError("Invalid trace length")
        sample, first = HEADER.unpack_from(packet)
        last = first + (len(packet)-HEADER.size)//ROW.size - 1
        if sample != response or sample <= self.report or first <= self.latest or last > sequence:
            raise ValueError("Out-of-order frame trace")
        rows = []
        for seq, client in enumerate(ROW.iter_unpack(memoryview(packet)[HEADER.size:]),first):
            if client[0] < 0 or min(client) < -1:
                raise ValueError("Invalid frame duration")
            server = self.ring[seq % 512]
            if server and server[0] == seq:
                rows.append([*server,*client])
        self.latest, self.report = last, sample
        return rows

    def write(self, folder, epoch, packet, response, sequence):
        rows = self.pair(packet,response,sequence)
        if rows:
            record = dict(epoch=epoch,sample=response,rows=rows)
            with (folder/"frames.jsonl").open("a", encoding="ascii") as f:
                f.write(json.dumps(record,separators=(",",":"))+"\n")
