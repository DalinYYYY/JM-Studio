"""Decode the N200 six-byte RS485 active upload stream."""

import math
from struct import Struct


def crc16_modbus(data: bytes) -> int:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0xA001 if crc & 1 else 0)
    return crc


class TorqueRs485Decoder:
    """Extract torque, speed and calculated power from a headerless byte stream."""

    _WORDS = Struct(">HH")
    _FRAME_LENGTH = _WORDS.size + 2
    _TORQUE_NEGATIVE = 0x8000
    _SPEED_MASK = 0x7FFF

    def __init__(self, *, torque_decimals=3, speed_decimals=0):
        self._torque_divisor = 10 ** torque_decimals
        self._speed_divisor = 10 ** speed_decimals
        self._pending = bytearray()
        self._synchronized = False
        self.rejected_bytes = 0

    def _valid_at(self, offset: int) -> bool:
        payload_end = offset + self._WORDS.size
        expected = int.from_bytes(self._pending[payload_end:offset + self._FRAME_LENGTH], "little")
        return crc16_modbus(self._pending[offset:payload_end]) == expected

    def feed(self, data: bytes) -> list[tuple[float, float, float]]:
        self._pending.extend(data)
        samples = []
        offset = 0
        last_start = len(self._pending) - self._FRAME_LENGTH
        while offset <= last_start:
            next_offset = offset + self._FRAME_LENGTH
            if self._valid_at(offset):
                if not self._synchronized:
                    # Two consecutive CRC checks acquire alignment on a stream without headers.
                    if next_offset > last_start:
                        break
                    self._synchronized = self._valid_at(next_offset)
                if self._synchronized:
                    torque_word, speed_word = self._WORDS.unpack_from(self._pending, offset)
                    torque = torque_word / self._torque_divisor
                    if speed_word & self._TORQUE_NEGATIVE:
                        torque = -torque
                    speed = (speed_word & self._SPEED_MASK) / self._speed_divisor
                    power = speed * (math.tau / 60.0) * torque
                    samples.append((speed, torque, power))
                    offset = next_offset
                    continue
            self._synchronized = False
            self.rejected_bytes += 1
            offset += 1
        del self._pending[:offset]
        return samples
