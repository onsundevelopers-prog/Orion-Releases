import asyncio
import struct
import random

# Standard 1-based Modbus Holding Registers
# Register 1: Voltage (kV * 10)  -> 5000 (500.0 kV)
# Register 2: Frequency (Hz * 100) -> 6000 (60.00 Hz)
# Register 3: Real Load (%)       -> 75%
# Register 4: Circuit Breaker     -> 1 (Closed/Active), 0 (Open/Tripped)
REGISTERS = [5000, 6000, 75, 1] + [0] * 20

async def physical_generator_loop():
    """Simulates synchronous generator inertia and load dynamics."""
    print("[Industrial RTU]: Generator inertia engine active on Port 5020...", flush=True)
    while True:
        await asyncio.sleep(1.0)
        if REGISTERS[4] == 1:
            # Only fluctuate normally if frequency hasn't been forced into fault state
            if REGISTERS[2] > 5950:
                REGISTERS[1] = int(5000 + random.uniform(-10, 10))
                REGISTERS[2] = int(6000 + random.uniform(-2, 2))
                REGISTERS[3] = int(75 + random.uniform(-3, 3))
        else:
            # Breaker tripped: line de-energized, reset internal frequency to nominal standby
            REGISTERS[1] = 0
            REGISTERS[2] = 6000
            REGISTERS[3] = 0

async def handle_modbus_client(reader, writer):
    """RFC-compliant Modbus TCP frame parser (MBAP Header + PDU)."""
    try:
        while True:
            # Read 7-byte Modbus Application Protocol (MBAP) Header
            mbap = await reader.readexactly(7)
            tid, pid, length, uid = struct.unpack(">HHHB", mbap)

            # Read Protocol Data Unit (PDU)
            pdu = await reader.readexactly(length - 1)
            func_code = pdu[0]

            # Function Code 03: Read Holding Registers
            if func_code == 3:
                start_addr, count = struct.unpack(">HH", pdu[1:5])
                # Handle both 0-based and 1-based addressing cleanly
                idx = start_addr if start_addr >= 1 else start_addr + 1
                regs = REGISTERS[idx : idx + count]
                if len(regs) < count:
                    regs += [0] * (count - len(regs))

                byte_count = count * 2
                res_pdu = struct.pack(">BB", 3, byte_count) + b"".join(
                    struct.pack(">H", r) for r in regs
                )
                res_mbap = struct.pack(">HHHB", tid, pid, len(res_pdu) + 1, uid)
                writer.write(res_mbap + res_pdu)
                await writer.drain()

            # Function Code 06: Write Single Register
            elif func_code == 6:
                reg_addr, reg_val = struct.unpack(">HH", pdu[1:5])
                idx = reg_addr if reg_addr >= 1 else reg_addr + 1
                if 0 < idx < len(REGISTERS):
                    REGISTERS[idx] = reg_val

                # If Breaker (Register 4) is closed (1), immediately restore nominal 60.00 Hz state
                if idx == 4 and reg_val == 1:
                    REGISTERS[1] = 5000
                    REGISTERS[2] = 6000
                    REGISTERS[3] = 75
                    print("[Modbus Write Single]: Register 4 set to 1 (Breaker CLOSED - Restored to 60.00 Hz)", flush=True)
                elif idx == 4 and reg_val == 0:
                    REGISTERS[1] = 0
                    REGISTERS[2] = 6000
                    REGISTERS[3] = 0
                    print("[Modbus Write Single]: Register 4 set to 0 (Breaker TRIPPED / OPEN)", flush=True)
                else:
                    print(f"[Modbus Write Single]: Register {idx} set to {reg_val}", flush=True)

                # Echo request back as standard Modbus FC06 response
                res_mbap = struct.pack(">HHHB", tid, pid, len(pdu) + 1, uid)
                writer.write(res_mbap + pdu)
                await writer.drain()

            # Function Code 16: Write Multiple Registers
            elif func_code == 16:
                start_addr, count, byte_count = struct.unpack(">HHB", pdu[1:6])
                idx = start_addr if start_addr >= 1 else start_addr + 1
                for i in range(count):
                    val = struct.unpack(">H", pdu[6 + i * 2 : 8 + i * 2])[0]
                    if 0 < idx + i < len(REGISTERS):
                        REGISTERS[idx + i] = val
                print(f"[Modbus Write Multiple]: Updated {count} registers starting at {idx}", flush=True)

                res_pdu = struct.pack(">BHH", 16, start_addr, count)
                res_mbap = struct.pack(">HHHB", tid, pid, len(res_pdu) + 1, uid)
                writer.write(res_mbap + res_pdu)
                await writer.drain()

    except (asyncio.IncompleteReadError, ConnectionResetError):
        pass
    finally:
        writer.close()

async def main():
    print("============================================================", flush=True)
    print("  ORION SUBSTATION OUTSTATION PLC // MODBUS TCP SERVER      ", flush=True)
    print("  Binding: 127.0.0.1:5020                                   ", flush=True)
    print("============================================================", flush=True)
    server = await asyncio.start_server(handle_modbus_client, "127.0.0.1", 5020)
    asyncio.create_task(physical_generator_loop())
    async with server:
        await server.serve_forever()

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n[Substation PLC]: Shutting down outstation.", flush=True)