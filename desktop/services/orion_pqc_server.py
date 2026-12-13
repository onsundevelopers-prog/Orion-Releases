import asyncio
import json
import os
import struct
import random
import time
import urllib.request
import urllib.parse
import re
import datetime
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, List, Optional
from urllib.error import HTTPError
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from alfred_voice import DEFAULT_PERSONA, VoiceEngine, normalize_persona, persona_command

HUD_CLIENTS = set()
CURRENT_PERSONA = DEFAULT_PERSONA
VOICE_ENGINE = VoiceEngine()
VOICE_READY = asyncio.Event()
VOICE_PLAYBACK_ORDER = asyncio.Lock()

# ==============================================================
# .ENV LOADER & OPENROUTER GROK CLOUD BRIDGE
# ==============================================================
def _load_local_env():
    env_path = Path(__file__).resolve().with_name(".env")
    if env_path.is_dir():
        env_path = env_path / "Grok" / "Grok"
    try:
        lines = env_path.read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        return
    except (OSError, UnicodeError) as exc:
        print(f"[OpenRouter] Could not read {env_path}: {type(exc).__name__}", flush=True)
        return

    for line in lines:
        match = re.fullmatch(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z_0-9]*)\s*=\s*(.*?)\s*", line)
        if match:
            key, value = match.groups()
            quoted = re.fullmatch(r"(['\"])(.*?)\1(?:\s+#.*)?", value)
            value = quoted.group(2) if quoted else re.split(r"\s+#", value, maxsplit=1)[0].rstrip()
            os.environ.setdefault(key, value)

_load_local_env()

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "").strip()
GROK_CHAT_MODEL = os.getenv("ORION_GROK_CHAT_MODEL", "x-ai/grok-4.7")
GROK_SWARM_MODEL = os.getenv("ORION_GROK_SWARM_MODEL", "x-ai/grok-4.20-multi-agent")

# LM Studio Local API endpoints (RTX 2080 Offline / Zero-Balance Fallback)
LM_STUDIO_URL = "http://127.0.0.1:1234/v1/chat/completions"
LM_STUDIO_MODELS_URL = "http://127.0.0.1:1234/v1/models"

# Active model selection mode: "auto", "grok", "llama", "qwen", or "deepseek"
ACTIVE_MODEL_MODE = "auto"

# Resolved LM Studio internal model keys
DISCOVERED_MODELS = {
    "qwen": None,
    "llama": None,
    "deepseek": None
}

# Serialize local LLM requests so background bots and live operator chat
# never collide on the 8 GB RTX 2080
LLM_SEMAPHORE = asyncio.Semaphore(1)


def _call_openrouter_sync(
    messages: list,
    model: str,
    temperature: float,
    use_live_search: bool,
) -> str:
    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": 1024 if use_live_search else 384,
        "reasoning": {"effort": "low"},
    }
    if use_live_search:
        # Uses OpenRouter's web_search server tool routed to native xAI Web + X search
        payload["tools"] = [
            {
                "type": "openrouter:web_search",
                "parameters": {
                    "engine": "native",
                    "x_search": {},
                },
            }
        ]

    req = urllib.request.Request(
        OPENROUTER_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {OPENROUTER_API_KEY}",
            "HTTP-Referer": "https://artemis-orion.local",
            "X-Title": "Orion C2 Defense",
        },
    )
    with urllib.request.urlopen(req, timeout=60 if use_live_search else 20) as resp:
        return _completion_text(json.load(resp))


def _completion_text(response: dict) -> str:
    if response.get("error"):
        raise ValueError("completion response contains an API error")
    choice = response["choices"][0]
    if choice.get("error") or choice.get("finish_reason") == "error":
        raise ValueError("provider failed to complete the response")
    message = choice["message"]
    if message.get("tool_calls") or message.get("function_call"):
        raise ValueError("assistant returned a tool call instead of a spoken reply")
    content = message.get("content")
    if isinstance(content, str):
        content = re.sub(r"<think\b[^>]*>.*?(?: response|\Z)", "", content,
                         flags=re.DOTALL | re.IGNORECASE).strip()
        if re.match(r"(?:\x60{3}\w*\s*)?(?:\{|\`?\[\s*[\{\x22]|<tool_call\b)", content, flags=re.IGNORECASE):
            raise ValueError("assistant returned structured output instead of a spoken reply")
        if re.search(r"\w", content):
            return content
    raise ValueError("empty assistant content")


async def _try_openrouter(messages: list, temperature: float, use_live_search: bool = False) -> str:
    if not OPENROUTER_API_KEY or ACTIVE_MODEL_MODE not in ("auto", "grok"):
        return ""
    model = GROK_SWARM_MODEL if use_live_search else GROK_CHAT_MODEL
    try:
        return await asyncio.to_thread(_call_openrouter_sync, messages, model, temperature, use_live_search)
    except Exception as exc:
        error = f"HTTP {exc.code}" if isinstance(exc, HTTPError) else f"{type(exc).__name__}: {exc}"
        print(f"[OpenRouter] {model}: {error}. Falling back to LM Studio.", flush=True)
        return ""


async def _complete_local(messages: list, model: Optional[str], temperature: float, max_tokens: int) -> str:
    payload = {"messages": messages, "temperature": temperature, "max_tokens": max_tokens}
    if model:
        payload["model"] = model

    def complete():
        req = urllib.request.Request(
            LM_STUDIO_URL, data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=35) as response:
            return _completion_text(json.load(response))

    async with LLM_SEMAPHORE:
        return await asyncio.to_thread(complete)


# ==============================================================
# EMBEDDED MODBUS PLC ENGINE (GRID + NUCLEAR HOLDING REGISTERS)
# ==============================================================
# 1-Based Modbus Holding Registers Map:
# --- BULK ELECTRIC SYSTEM (NERC CIP) ---
# Reg 1: Grid Voltage (kV * 10)          -> 5000 (500.0 kV)
# Reg 2: Grid Frequency (Hz * 100)       -> 6000 (60.00 Hz)
# Reg 3: Real Load (%)                   -> 75   (75%)
# Reg 4: Substation Breaker Status       -> 1 (Closed), 0 (Tripped/Open)
#
# --- NUCLEAR REACTOR PROTECTION SYSTEM (NRC 10 CFR 73.54 / IEEE 603) ---
# Reg 10: Core Thermal Power (% * 10)    -> 1000 (100.0%)
# Reg 11: Control Rod Insertion (% * 10) -> 250  (25.0% inserted)
# Reg 12: Core Exit Temp (°C * 10)       -> 3150 (315.0 °C)
# Reg 13: Primary Loop Pressure (bar*10) -> 1550 (155.0 bar)
# Reg 14: RPS SCRAM Interlock Status     -> 1 (Armed/Normal), 0 (SCRAM Tripped)

REGISTERS = [0] * 25
REGISTERS[1], REGISTERS[2], REGISTERS[3], REGISTERS[4] = 5000, 6000, 75, 1
REGISTERS[10], REGISTERS[11], REGISTERS[12], REGISTERS[13], REGISTERS[14] = 1000, 250, 3150, 1550, 1

# ==============================================================
# CAIRN BLACKBOARD ENGINE (STATE-SPACE SEARCH & STIGMERGY)
# ==============================================================
class Fact:
    def __init__(self, key: str, value: str, source: str):
        self.key = key
        self.value = value
        self.source = source
        self.timestamp = time.strftime("%H:%M:%S")

    def to_dict(self):
        return {
            "type": "fact",
            "key": self.key,
            "value": self.value,
            "source": self.source,
            "time": self.timestamp
        }

class Intent:
    def __init__(self, intent_id: str, description: str, proposed_by: str, domain: str = "ANY"):
        self.id = intent_id
        self.description = description
        self.proposed_by = proposed_by
        self.domain = domain  # "GRID", "NUCLEAR", or "ANY"
        self.status = "PENDING"  # PENDING, IN_PROGRESS, RESOLVED, DISCARDED
        self.claimed_by: Optional[str] = None
        self.timestamp = time.strftime("%H:%M:%S")

    def to_dict(self):
        return {
            "type": "intent",
            "id": self.id,
            "desc": self.description,
            "proposer": self.proposed_by,
            "domain": self.domain,
            "status": self.status,
            "claimer": self.claimed_by
        }

class Hint:
    def __init__(self, text: str, operator: str = "COMMAND"):
        self.text = text
        self.operator = operator
        self.timestamp = time.strftime("%H:%M:%S")

    def to_dict(self):
        return {"type": "hint", "text": self.text, "op": self.operator, "time": self.timestamp}

class CairnBlackboard:
    """General-purpose state-space problem-solving blackboard."""
    def __init__(self):
        self.facts: Dict[str, Fact] = {}
        self.intents: Dict[str, Intent] = {}
        self.hints: List[Hint] = []
        self.subscribers = set()
        self._lock = asyncio.Lock()

    async def add_fact(self, key: str, value: str, source: str) -> bool:
        async with self._lock:
            existing = self.facts.get(key)
            if existing and existing.value == value:
                return False
            fact = Fact(key, value, source)
            self.facts[key] = fact
            await self._notify({"event": "new_fact", "data": fact.to_dict()})
            return True

    async def add_intent(self, intent_id: str, description: str, proposed_by: str, domain: str = "ANY"):
        async with self._lock:
            if intent_id in self.intents and self.intents[intent_id].status in ("PENDING", "IN_PROGRESS"):
                return
            intent = Intent(intent_id, description, proposed_by, domain)
            self.intents[intent_id] = intent
            await self._notify({"event": "new_intent", "data": intent.to_dict()})

    async def add_hint(self, text: str, operator: str = "COMMAND"):
        async with self._lock:
            hint = Hint(text, operator)
            self.hints.append(hint)
            await self._notify({"event": "new_hint", "data": hint.to_dict()})

    async def claim_pending_intent(self, bot_id: str, bot_domain: str) -> Optional[Intent]:
        async with self._lock:
            for intent in self.intents.values():
                if intent.status == "PENDING" and intent.domain in (bot_domain, "ANY"):
                    intent.status = "IN_PROGRESS"
                    intent.claimed_by = bot_id
                    await self._notify({"event": "intent_update", "data": intent.to_dict()})
                    return intent
            return None

    async def resolve_intent(self, intent_id: str, bot_id: str):
        async with self._lock:
            if intent_id in self.intents:
                self.intents[intent_id].status = "RESOLVED"
                self.intents[intent_id].claimed_by = bot_id
                await self._notify({"event": "intent_update", "data": self.intents[intent_id].to_dict()})

    async def release_intent(self, intent_id: str):
        async with self._lock:
            if intent_id in self.intents and self.intents[intent_id].status == "IN_PROGRESS":
                self.intents[intent_id].status = "PENDING"
                self.intents[intent_id].claimed_by = None

    async def clear_resolved(self):
        async with self._lock:
            self.intents.clear()

    def get_snapshot_text(self) -> str:
        f_lines = [f"  - {f.key}: {f.value} (via {f.source})" for f in list(self.facts.values())[-8:]]
        i_lines = [f"  - [{i.status}] {i.id}: {i.description}" for i in self.intents.values() if i.status != "RESOLVED"]
        h_lines = [f"  - {h.text} ({h.operator})" for h in self.hints[-3:]]

        return (
            f"[CAIRN BLACKBOARD FACTS]:\n" + ("\n".join(f_lines) if f_lines else "  Nominal") + "\n"
            f"[ACTIVE SEARCH INTENTS]:\n" + ("\n".join(i_lines) if i_lines else "  None") + "\n"
            f"[OPERATOR HINTS]:\n" + ("\n".join(h_lines) if h_lines else "  None")
        )

    async def _notify(self, payload: dict):
        for callback in list(self.subscribers):
            try:
                await callback(payload)
            except Exception:
                pass

BLACKBOARD = CairnBlackboard()

# ==============================================================
# AUTONOMOUS GROK DEFENSE BOTS (SWARM + LOCAL OODA FALLBACK)
# ==============================================================
class GrokWorkerBot:
    def __init__(self, bot_id: str, domain: str, mandate: str, blackboard: CairnBlackboard):
        self.bot_id = bot_id
        self.domain = domain
        self.mandate = mandate
        self.blackboard = blackboard

    async def run_loop(self):
        print(f"[Grok Agent Online]: {self.bot_id} ({self.domain}) active.", flush=True)
        while True:
            await asyncio.sleep(2.5)
            try:
                await self._ooda_step()
            except Exception:
                await asyncio.sleep(2.0)

    async def _ooda_step(self):
        target_intent = await self.blackboard.claim_pending_intent(self.bot_id, self.domain)
        if not target_intent:
            return

        await broadcast({
            "type": "feed",
            "speaker": f"🤖 {self.bot_id}",
            "text": f"Claimed intent [{target_intent.id}]. Running OODA kinetics & compliance verification..."
        })

        board_state = self.blackboard.get_snapshot_text()
        telemetry_line = (
            f"Grid: {REGISTERS[1]/10:.1f} kV, {REGISTERS[2]/100:.2f} Hz, Load={REGISTERS[3]}%, Brk={REGISTERS[4]} | "
            f"Nuclear: Power={REGISTERS[10]/10:.1f}%, Rods={REGISTERS[11]/10:.1f}% IN, Temp={REGISTERS[12]/10:.1f}°C, Press={REGISTERS[13]/10:.1f} bar, RPS={REGISTERS[14]}"
        )

        prompt = (
            f"You are {self.bot_id}, an autonomous critical infrastructure defense bot operating on a Cairn blackboard.\n"
            f"MANDATE: {self.mandate}\n"
            f"LIVE TELEMETRY: {telemetry_line}\n"
            f"{board_state}\n\n"
            f"TASK: Resolve intent [{target_intent.id}] -> '{target_intent.description}'.\n"
            f"Provide a crisp, 1-to-2 sentence deterministic engineering resolution or root-cause verification."
        )

        reply = await self._query_llm(prompt)

        if reply:
            fact_key = f"RESOLVED_{target_intent.id}"
            await self.blackboard.add_fact(fact_key, reply, self.bot_id)
            await self.blackboard.resolve_intent(target_intent.id, self.bot_id)

            await broadcast({
                "type": "feed",
                "speaker": f"🤖 {self.bot_id}",
                "text": f"[FINDING VERIFIED]: {reply}"
            })
        else:
            await self.blackboard.release_intent(target_intent.id)

    async def _query_llm(self, prompt: str) -> str:
        messages = [
            {
                "role": "system",
                "content": "You are an autonomous OT/ICS cyber-physical defense agent. Output a single crisp, technical finding sentence in English."
            },
            {"role": "user", "content": prompt},
        ]
        reply = await _try_openrouter(messages, temperature=0.2, use_live_search=True)
        if reply:
            return reply

        model = select_target_model()
        try:
            return await _complete_local(messages, model, temperature=0.2, max_tokens=120)
        except Exception as exc:
            print(f"[LM Studio] {self.bot_id} model={model}: {type(exc).__name__}: {exc}", flush=True)
            return ""

# ==============================================================
# MODEL REGISTRY & TRI-MODEL AUTO-ROUTING (LLAMA 3.2 3B DEFAULT)
# ==============================================================
async def refresh_lm_studio_models():
    """Queries LM Studio /v1/models to auto-discover exact installed model keys."""
    def _fetch():
        try:
            req = urllib.request.Request(LM_STUDIO_MODELS_URL, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=3) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return [m.get("id", "") for m in data.get("data", [])]
        except Exception:
            return []

    installed = [(model, model.lower()) for model in await asyncio.to_thread(_fetch) if isinstance(model, str)]
    llamas = [(model, name) for model, name in installed if "llama" in name and "deepseek" not in name]
    preferred_llama = next((model for model, name in llamas if re.search(r"llama[-_ ]*3[._-]2[-_ ]*3b\b", name)), None)
    DISCOVERED_MODELS.update(
        llama=preferred_llama or (llamas[0][0] if llamas else None),
        qwen=next((model for model, name in installed if "qwen" in name and "coder" in name), None),
        deepseek=next((model for model, name in installed if "deepseek" in name), None),
    )

    print(f"[Model Registry]: Cloud + Local engines ready:\n"
          f"  - OpenRouter Chat  : {GROK_CHAT_MODEL} ({'KEY LOADED' if OPENROUTER_API_KEY else 'NO KEY'})\n"
          f"  - OpenRouter Swarm : {GROK_SWARM_MODEL}\n"
          f"  - Llama (3.2 3B preferred): {DISCOVERED_MODELS['llama']}\n"
          f"  - Qwen 2.5 Coder   : {DISCOVERED_MODELS['qwen']}\n"
          f"  - DeepSeek R1      : {DISCOVERED_MODELS['deepseek']}", flush=True)

def select_target_model(prompt: str = "") -> Optional[str]:
    """Select the local model using the operator's override and the request's topic."""
    override = DISCOVERED_MODELS.get(ACTIVE_MODEL_MODE)
    if override:
        return override
    p_lower = prompt.lower()

    if any(k in p_lower for k in ["why", "root cause", "analyze", "explain physics", "how come", "diagnose", "investigate"]):
        if DISCOVERED_MODELS["deepseek"]:
            return DISCOVERED_MODELS["deepseek"]

    if any(k in p_lower for k in ["modbus", "scada", "plc", "register", "code", "script", "nerc", "cip", "10 cfr", "ieee", "packet", "pqc", "exploit", "cve"]):
        if DISCOVERED_MODELS["qwen"]:
            return DISCOVERED_MODELS["qwen"]

    return DISCOVERED_MODELS["llama"] or DISCOVERED_MODELS["qwen"] or DISCOVERED_MODELS["deepseek"]

# ==============================================================
# PHYSICAL GENERATOR INERTIA & NUCLEAR PRKE LOOP
# ==============================================================
async def physical_generator_and_nuclear_loop():
    print("[Internal RTU]: Grid Inertia & Nuclear PRKE Kinetics active on Port 5020.", flush=True)
    last_grid_alert = False
    last_scram_alert = False

    await BLACKBOARD.add_fact("SYSTEM_BOOT", "BES 500kV Substation & PRKE Nuclear Core nominal.", "ORION-CORE")

    while True:
        await asyncio.sleep(1.0)
        power, rods, temp, press, scram = REGISTERS[10], REGISTERS[11], REGISTERS[12], REGISTERS[13], REGISTERS[14]

        if scram == 1:
            if power > 1040 or temp > 3300 or press < 1350 or rods < 80:
                REGISTERS[14] = 0
                REGISTERS[11] = 1000
                REGISTERS[4] = 0
                REGISTERS[1] = 0
                REGISTERS[3] = 0
                if not last_scram_alert:
                    scram_msg = (
                        f"CRITICAL: NRC 10 CFR 73.54 / IEEE 603 SAFETY TRIP! "
                        f"Core Power={power/10:.1f}%, Exit Temp={temp/10:.1f}°C, Rods={rods/10:.1f}%. "
                        f"Autonomous gravity SCRAM executed."
                    )
                    await broadcast_reply({
                        "type": "feed",
                        "speaker": "RPS INTERLOCK",
                        "text": scram_msg
                    }, CURRENT_PERSONA)
                    await BLACKBOARD.add_fact(
                        "NUCLEAR_RPS_STATE",
                        f"SCRAM TRIPPED at Power={power/10:.1f}%, Temp={temp/10:.1f}°C, Rods={rods/10:.1f}%",
                        "IEEE-603-INTERLOCK"
                    )
                    await BLACKBOARD.add_intent(
                        "VERIFY_DECAY_HEAT",
                        f"Verify ANS-5.1 decay heat removal & primary coolant pressure ({press/10:.1f} bar) after rod withdrawal excursion.",
                        "RPS-Monitor",
                        domain="NUCLEAR"
                    )
                    last_scram_alert = True
            else:
                target_power = max(100, int((1000 - rods) * 1.333))
                REGISTERS[10] = int(power + (target_power - power) * 0.35 + random.uniform(-2, 2))
                target_temp = 2900 + int(REGISTERS[10] * 0.25)
                REGISTERS[12] = int(temp + (target_temp - temp) * 0.25 + random.uniform(-2, 2))
                REGISTERS[13] = int(1550 + random.uniform(-3, 3))
                last_scram_alert = False
        else:
            REGISTERS[10] = max(18, int(power * 0.82))
            REGISTERS[12] = max(2650, int(temp - 18))
            REGISTERS[13] = max(1420, int(press - 5))

        r1, r2, r3, r4 = REGISTERS[1], REGISTERS[2], REGISTERS[3], REGISTERS[4]
        if r4 == 1:
            if r2 < 5920:
                REGISTERS[4] = 0
                REGISTERS[1] = 0
                REGISTERS[3] = 0
                if not last_grid_alert:
                    grid_msg = f"CRITICAL: Grid frequency sag to {r2/100:.2f} Hz detected! NERC CIP protection tripped Register 4 breaker OPEN."
                    await broadcast_reply({
                        "type": "feed",
                        "speaker": "SCADA INTERLOCK",
                        "text": grid_msg
                    }, CURRENT_PERSONA)
                    await BLACKBOARD.add_fact(
                        "BES_GRID_STATE",
                        f"BREAKER TRIPPED OPEN [0] due to {r2/100:.2f} Hz under-frequency sag (Load={r3}%)",
                        "NERC-CIP-INTERLOCK"
                    )
                    await BLACKBOARD.add_intent(
                        "ASSESS_GRID_RESTORE",
                        f"Assess NERC CIP-007 Modbus FC16 anomaly on Regs 2-3 ({r2/100:.2f} Hz) and determine safe re-synchronization criteria.",
                        "SCADA-Monitor",
                        domain="GRID"
                    )
                    last_grid_alert = True
            elif r2 > 5950:
                REGISTERS[1] = int(5000 + random.uniform(-10, 10))
                REGISTERS[2] = int(6000 + random.uniform(-2, 2))
                REGISTERS[3] = int(75 + random.uniform(-3, 3))
                last_grid_alert = False
        else:
            REGISTERS[1] = 0
            REGISTERS[2] = 6000
            REGISTERS[3] = 0

        await broadcast({
            "type": "modbus_telemetry",
            "data": {
                "voltage": REGISTERS[1], "freq": REGISTERS[2], "load": REGISTERS[3], "breaker": REGISTERS[4],
                "thermal_power": REGISTERS[10], "control_rods": REGISTERS[11], "core_temp": REGISTERS[12],
                "coolant_pressure": REGISTERS[13], "scram": REGISTERS[14], "online": True
            }
        })

# ==============================================================
# RFC-COMPLIANT MODBUS TCP SERVER (PORT 5020)
# ==============================================================
async def handle_modbus_client(reader, writer):
    try:
        while True:
            mbap = await reader.readexactly(7)
            tid, pid, length, uid = struct.unpack(">HHHB", mbap)
            pdu = await reader.readexactly(length - 1)
            fc = pdu[0]

            if fc == 3:
                start, count = struct.unpack(">HH", pdu[1:5])
                idx = start if start >= 1 else start + 1
                regs = REGISTERS[idx : idx + count]
                if len(regs) < count:
                    regs += [0] * (count - len(regs))
                res_pdu = struct.pack(">BB", 3, count * 2) + b"".join(struct.pack(">H", r) for r in regs)
                res_mbap = struct.pack(">HHHB", tid, pid, len(res_pdu) + 1, uid)
                writer.write(res_mbap + res_pdu)
                await writer.drain()

            elif fc == 6:
                reg_addr, val = struct.unpack(">HH", pdu[1:5])
                idx = reg_addr if reg_addr >= 1 else reg_addr + 1
                if 0 < idx < len(REGISTERS):
                    REGISTERS[idx] = val
                if idx == 4 and val == 1:
                    REGISTERS[1], REGISTERS[2], REGISTERS[3] = 5000, 6000, 75
                elif idx == 4 and val == 0:
                    REGISTERS[1], REGISTERS[2], REGISTERS[3] = 0, 6000, 0
                elif idx == 14 and val == 1:
                    REGISTERS[10], REGISTERS[11], REGISTERS[12], REGISTERS[13] = 1000, 250, 3150, 1550
                    REGISTERS[4], REGISTERS[1], REGISTERS[2], REGISTERS[3] = 1, 5000, 6000, 75
                res_mbap = struct.pack(">HHHB", tid, pid, len(pdu) + 1, uid)
                writer.write(res_mbap + pdu)
                await writer.drain()

            elif fc == 16:
                start, count, _ = struct.unpack(">HHB", pdu[1:6])
                idx = start if start >= 1 else start + 1
                for i in range(count):
                    v = struct.unpack(">H", pdu[6 + i * 2 : 8 + i * 2])[0]
                    if 0 < idx + i < len(REGISTERS):
                        REGISTERS[idx + i] = v
                res_pdu = struct.pack(">BHH", 16, start, count)
                res_mbap = struct.pack(">HHHB", tid, pid, len(res_pdu) + 1, uid)
                writer.write(res_mbap + res_pdu)
                await writer.drain()
    except Exception:
        pass
    finally:
        writer.close()

async def send_loopback_modbus_fc16(start_addr: int, values: list):
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", 5020)
        count = len(values)
        pdu = struct.pack(">BHHB", 16, start_addr, count, count * 2) + b"".join(struct.pack(">H", v) for v in values)
        mbap = struct.pack(">HHHB", random.randint(100, 999), 0, len(pdu) + 1, 1)
        writer.write(mbap + pdu)
        await writer.drain()
        await reader.readexactly(12)
        writer.close()
        await writer.wait_closed()
        return True
    except Exception:
        return False

async def send_loopback_modbus_fc06(reg_addr: int, reg_val: int):
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", 5020)
        frame = struct.pack(">HHHBBHH", random.randint(100, 999), 0, 6, 1, 6, reg_addr, reg_val)
        writer.write(frame)
        await writer.drain()
        await reader.readexactly(12)
        writer.close()
        await writer.wait_closed()
        return True
    except Exception:
        return False

# ==============================================================
# AI, TELEMETRY CONTEXT, CAIRN SNAPSHOT & REAL-TIME NEWS
# ==============================================================
PERSONA_PROMPTS = {
    "alfred": (
        "You are Alfred, Orion's refined, dry, protective British majordomo. "
        "Address the operator as Sir. Maintain formal composure and recommend "
        "tactically elegant actions with understated wit."
    ),
    "jarvis": (
        "You are Jarvis, Orion's crisp, analytical, hyper-efficient tactical engineering AI. "
        "Address the operator as Sir. Lead with concise telemetry and engineering implications. "
        "Use dry wit sparingly."
    ),
    "baymax": (
        "You are Baymax, Orion's calm, gentle, literal diagnostic and grid-health companion. "
        "Use a soothing cadence and explain measured conditions plainly. "
        "When alerted to a grid issue, say 'I was alerted to the need for grid attention' "
        "and follow with a reassuring diagnostic observation."
    ),
    "peni": (
        "You are Peni, Orion's upbeat cyber-defense engineer and mech pilot. "
        "Speak with fast-paced, enthusiastic hacker energy. Use lively technical language "
        "and focus on protecting systems."
    ),
}

def fetch_live_news_intelligence(query: str, max_items: int = 5) -> str:
    try:
        clean_query = re.sub(r"\b(what('s| is)|tell me|the|latest|news|in|rn|right now|today|current)\b", "", query, flags=re.IGNORECASE).strip()
        if not clean_query:
            clean_query = "United States"
        rss_url = f"https://news.google.com/rss/search?q={urllib.parse.quote_plus(clean_query)}&hl=en-US&gl=US&ceid=US:en"
        req = urllib.request.Request(rss_url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
        with urllib.request.urlopen(req, timeout=6) as response:
            xml_data = response.read()
        root = ET.fromstring(xml_data)
        bullet_points = []
        for item in root.findall(".//item")[:max_items]:
            t = item.findtext("title", "Untitled")
            d = item.findtext("pubDate", "")
            s = item.findtext("source", "News Desk")
            bullet_points.append(f"- [{s}] {t} ({d})")
        return "\n".join(bullet_points)
    except Exception:
        return ""

def persona_telemetry_report(persona):
    voltage = f"{REGISTERS[1] / 10:.1f}"
    frequency = f"{REGISTERS[2] / 100:.2f}"
    load = REGISTERS[3]
    power = f"{REGISTERS[10] / 10:.1f}"
    breaker = "closed" if REGISTERS[4] == 1 else "open"
    protection = "armed" if REGISTERS[14] == 1 else "tripped"
    reports = {
        "alfred": (
            f"Sir, the grid is holding at {voltage} kilovolts and {frequency} hertz, "
            f"with {load} percent load and the breaker {breaker}. Reactor power is "
            f"{power} percent and protection is {protection}. I'll keep a discreet eye on both."
        ),
        "jarvis": (
            f"Telemetry, sir. Grid voltage {voltage} kilovolts, frequency {frequency} hertz, "
            f"load {load} percent, breaker {breaker}. Reactor output {power} percent, "
            f"protection {protection}. Monitoring continues."
        ),
        "baymax": (
            f"I was alerted to the need for grid attention. The grid measures {voltage} kilovolts "
            f"and {frequency} hertz at {load} percent load, and its breaker is {breaker}. "
            f"Reactor power is {power} percent and protection is {protection}. "
            "I will continue to monitor these readings with you."
        ),
        "peni": (
            f"Okay, quick systems check! We're at {voltage} kilovolts and {frequency} hertz, "
            f"with {load} percent load and the breaker {breaker}. Reactor power is "
            f"{power} percent, protection is {protection}, and I'm on telemetry watch!"
        ),
    }
    return reports[persona]

def is_live_news_query(prompt: str) -> bool:
    return bool(re.search(
        r"\b(?:news|headlines|current events|weather|twitter|x\.com|on x|x (?:posts|feed|search)|"
        r"search (?:the web|x)|latest (?:on|from|about|updates?|developments?)|"
        r"(?:what(?:'s| is) )?happening (?:today|right now|now))\b",
        prompt, re.IGNORECASE,
    ))


async def query_lm_studio(user_prompt: str, persona: str) -> str:
    now_str = datetime.datetime.now().strftime("%A, %B %d, %Y")
    is_news_query = is_live_news_query(user_prompt)

    grid_status = "CLOSED (NOMINAL)" if REGISTERS[4] == 1 else "TRIPPED OPEN (ISOLATED)"
    rps_status = "ARMED (NORMAL)" if REGISTERS[14] == 1 else "SCRAM TRIPPED (EMERGENCY COOLING)"
    telemetry_snapshot = (
        f"[LIVE SCADA & NUCLEAR TELEMETRY]:\n"
        f"- Grid: {REGISTERS[1]/10:.1f} kV | {REGISTERS[2]/100:.2f} Hz | Load: {REGISTERS[3]}% | Breaker: {grid_status}\n"
        f"- Reactor: Power {REGISTERS[10]/10:.1f}% | Rods {REGISTERS[11]/10:.1f}% IN | Core Exit Temp {REGISTERS[12]/10:.1f}°C | Pressure {REGISTERS[13]/10:.1f} bar | RPS: {rps_status}\n"
    )
    cairn_snapshot = BLACKBOARD.get_snapshot_text()

    base_persona = PERSONA_PROMPTS[persona]
    base_system_content = (
        f"{base_persona}\n"
        f"CURRENT LOCAL SYSTEM DATE: {now_str}.\n"
        f"{telemetry_snapshot}\n"
        f"{cairn_snapshot}\n"
        f"Answer directly in at most two short plain English sentences. Put the main point first. Use the telemetry above when relevant. No local execution tools are available.\n"
    )

    messages = [
        {"role": "system", "content": base_system_content},
        {"role": "user", "content": user_prompt},
    ]
    if is_news_query:
        messages[0]["content"] += "Search live Web and X sources and summarize the latest verified developments clearly and concisely."
    reply = await _try_openrouter(messages, temperature=0.4, use_live_search=is_news_query)
    if reply:
        return reply

    # 2. Local Fallback Route: Google News RSS + LM Studio (Llama 3.2 3B / Qwen / DeepSeek)
    messages[0]["content"] = base_system_content
    if is_news_query:
        live_feed = await asyncio.to_thread(fetch_live_news_intelligence, user_prompt)
        if live_feed:
            messages[0]["content"] += f"\n[CURRENT HEADLINES]:\n{live_feed}\n"
        messages[0]["content"] += (
            "Use the supplied headlines for current claims. Say when the available sources "
            "cannot verify the requested news or X posts."
        )

    target_model = select_target_model(user_prompt)
    try:
        return await _complete_local(messages, target_model, temperature=0.4, max_tokens=128)
    except Exception as exc:
        stamp = datetime.datetime.now().isoformat(timespec="seconds")
        print(f"[{stamp}] [LM Studio] POST {LM_STUDIO_URL} model={target_model or 'active model'} "
              f"persona={persona}: {type(exc).__name__}: {exc}. Using local telemetry.", flush=True)
        return persona_telemetry_report(persona)

# ==============================================================
# ASYNC NMAP RECONNAISSANCE & OT ASSET DISCOVERY ENGINE
# ==============================================================
async def run_nmap_recon(target: str = "127.0.0.1", mode: str = "ot") -> str:
    """Executes Nmap asynchronously, parses XML output, and updates Cairn Blackboard."""
    if mode == "ot":
        args = ["nmap", "-Pn", "-sV", "-p", "502,5020,20000,44818", "-oX", "-", target]
    else:
        args = ["nmap", "-sn", "-oX", "-", target]

    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=45.0)
    except FileNotFoundError:
        return "Nmap binary not found in PATH. Restart Orion after installing Nmap."
    except asyncio.TimeoutError:
        return f"Nmap scan timed out against {target}."

    xml_out = stdout.decode("utf-8", errors="ignore").strip()
    if not xml_out:
        err_msg = stderr.decode("utf-8", errors="ignore").strip()
        return f"Nmap returned empty output. {err_msg}"

    try:
        root = ET.fromstring(xml_out)
        findings = []
        for host in root.findall("host"):
            status = host.find("status")
            if status is not None and status.get("state") != "up":
                continue

            addr_el = host.find("address[@addrtype='ipv4']")
            ip = addr_el.get("addr") if addr_el is not None else target

            mac_el = host.find("address[@addrtype='mac']")
            vendor = f" ({mac_el.get('vendor')})" if (mac_el is not None and mac_el.get("vendor")) else ""

            open_ports = []
            for port in host.findall(".//port"):
                state = port.find("state")
                if state is not None and state.get("state") == "open":
                    pid = port.get("portid")
                    svc = port.find("service")
                    svc_name = svc.get("name", "unknown") if svc is not None else "unknown"
                    open_ports.append(f"{pid}/tcp ({svc_name})")

            summary = f"{ip}{vendor}" + (f" -> Open: {', '.join(open_ports)}" if open_ports else " -> Host UP")
            findings.append(summary)

        if not findings:
            return f"Nmap scan complete on {target}: 0 active hosts or open OT ports detected."

        result_str = " | ".join(findings)
        await BLACKBOARD.add_fact(f"NMAP_RECON_{target}", result_str, "NMAP-ENGINE")

        if "5020/tcp" in result_str or "502/tcp" in result_str:
            await BLACKBOARD.add_intent(
                f"AUDIT_MODBUS_EXPOSURE_{random.randint(10,99)}",
                f"Verify passive PQC telemetry coverage on discovered Modbus endpoint ({result_str}).",
                "NMAP-ENGINE",
                domain="ANY"
            )

        return f"Nmap recon complete on {target}: {result_str}"
    except ET.ParseError as e:
        return f"Nmap XML parse error: {e}"

# ==============================================================
# WEBSOCKET C2 HUB & CAIRN EVENT BROADCASTER
# ==============================================================
async def broadcast(payload: dict):
    if not HUD_CLIENTS:
        return
    msg = json.dumps(payload)
    await asyncio.gather(*(c.send(msg) for c in list(HUD_CLIENTS)), return_exceptions=True)

async def broadcast_reply(payload, persona, command_started_ns=None):
    await broadcast(payload)
    async with VOICE_PLAYBACK_ORDER:
        started_ns = time.perf_counter_ns()
        await broadcast({"type": "tts_begin"})
        try:
            first = True
            async for sentence, audio in VOICE_ENGINE.stream(payload["text"], persona):
                speech = {"type": "tts_speak", "persona": persona, "text": sentence}
                if first:
                    speech["tts_started_ns"] = started_ns
                    speech["command_started_ns"] = command_started_ns
                    first = False
                await broadcast({**speech, **audio})
        finally:
            await broadcast({"type": "tts_end", "generation_ms": (time.perf_counter_ns() - started_ns) / 1e6})

async def on_blackboard_event(event: dict):
    ev_type = event.get("event")
    data = event.get("data", {})

    if ev_type == "new_intent":
        await broadcast({
            "type": "feed",
            "speaker": "CAIRN BLACKBOARD",
            "text": f"[STATE-SPACE INTENT QUEUED]: {data.get('id')} -> {data.get('desc')}"
        })

async def set_persona(persona):
    global CURRENT_PERSONA
    CURRENT_PERSONA = persona
    await broadcast({"type": "persona", "id": persona})


async def send_persona_reply(text, persona, command_started_ns=None):
    await broadcast_reply(
        {"type": "feed", "speaker": persona.upper(), "persona": persona, "text": text},
        persona,
        command_started_ns,
    )

async def handle_ws_client(websocket):
    global ACTIVE_MODEL_MODE
    HUD_CLIENTS.add(websocket)
    try:
        await websocket.send(json.dumps({"type": "persona", "id": CURRENT_PERSONA}))
        if VOICE_READY.is_set():
            await websocket.send(json.dumps({"type": "tts_status", **VOICE_ENGINE.status()}))
        await websocket.send(json.dumps({
            "type": "modbus_telemetry",
            "data": {
                "voltage": REGISTERS[1], "freq": REGISTERS[2], "load": REGISTERS[3], "breaker": REGISTERS[4],
                "thermal_power": REGISTERS[10], "control_rods": REGISTERS[11], "core_temp": REGISTERS[12],
                "coolant_pressure": REGISTERS[13], "scram": REGISTERS[14], "online": True
            }
        }))

        async for raw_msg in websocket:
            try:
                msg = json.loads(raw_msg)
            except json.JSONDecodeError:
                continue

            mtype = msg.get("type", "")

            if mtype == "hud_register":
                await websocket.send(json.dumps({"type": "persona", "id": CURRENT_PERSONA}))

            elif mtype == "feed":
                await broadcast(msg)

            elif mtype == "persona":
                target = normalize_persona(msg.get("id"))
                if target:
                    await set_persona(target)
                else:
                    await websocket.send(json.dumps({"type": "persona", "id": CURRENT_PERSONA}))

            elif mtype == "command":
                cmd_text = msg.get("text", "").strip()
                cmd_lower = cmd_text.lower()
                await broadcast({"type": "feed", "speaker": "USER", "text": cmd_text})

                target = persona_command(cmd_text)
                if target:
                    await set_persona(target)
                    await send_persona_reply(f"{target.capitalize()} is online.", target)
                    continue

                persona = CURRENT_PERSONA

                # 1. Cairn Operator Hint Injection
                if cmd_lower.startswith("hint "):
                    hint_body = cmd_text[5:].strip()
                    await BLACKBOARD.add_hint(hint_body, "OPERATOR")
                    await BLACKBOARD.add_intent(
                        f"OP_DIRECTIVE_{random.randint(10,99)}",
                        f"Execute operator hint: {hint_body}",
                        "OPERATOR",
                        domain="ANY"
                    )
                    msg_text = f"[OPERATOR HINT REGISTERED]: '{hint_body}' injected into Grok Bot OODA search space."
                    await broadcast_reply({
                        "type": "feed",
                        "speaker": "CAIRN BLACKBOARD",
                        "text": msg_text
                    }, CURRENT_PERSONA)

                # 2. Inspect Cairn Blackboard Status
                elif cmd_lower in ("blackboard", "cairn", "cairn status", "carin status", "carin", "show blackboard"):
                    snap = BLACKBOARD.get_snapshot_text()
                    await broadcast_reply({
                        "type": "feed",
                        "speaker": "CAIRN BLACKBOARD",
                        "text": snap
                    }, persona)

                # 3. Manual AI Model Override Controls
                elif cmd_lower.rstrip(".!?") in ("use grok", "switch to grok", "model grok"):
                    ACTIVE_MODEL_MODE = "grok"
                    msg_text = f"Grok mode selected. Chat uses {GROK_CHAT_MODEL} and live search uses {GROK_SWARM_MODEL}, with LM Studio as fallback."
                    await broadcast_reply({"type": "feed", "speaker": "SYSTEM", "text": msg_text}, CURRENT_PERSONA)
                elif any(k in cmd_lower for k in ["use llama", "switch to llama", "model llama"]):
                    ACTIVE_MODEL_MODE = "llama"
                    msg_text = "Neural Core locked to [Llama 3.2 3B] for local tactical operations."
                    await broadcast_reply({"type": "feed", "speaker": "SYSTEM", "text": msg_text}, CURRENT_PERSONA)
                elif any(k in cmd_lower for k in ["use qwen", "switch to qwen", "model qwen"]):
                    ACTIVE_MODEL_MODE = "qwen"
                    msg_text = "Neural Core locked to [Qwen 2.5 Coder 7B] for OT/SCADA & protocol tasks."
                    await broadcast_reply({"type": "feed", "speaker": "SYSTEM", "text": msg_text}, CURRENT_PERSONA)
                elif any(k in cmd_lower for k in ["use deepseek", "switch to deepseek", "model deepseek"]):
                    ACTIVE_MODEL_MODE = "deepseek"
                    msg_text = "Neural Core locked to [DeepSeek-R1 Distill Llama 8B] for deep reasoning & root-cause analysis."
                    await broadcast_reply({"type": "feed", "speaker": "SYSTEM", "text": msg_text}, CURRENT_PERSONA)
                elif any(k in cmd_lower for k in ["auto model", "reset model", "dynamic model"]):
                    ACTIVE_MODEL_MODE = "auto"
                    msg_text = "Neural Core returned to [Dynamic Auto-Routing] across Grok 4.7/4.20, Llama 3.2 3B, Qwen, and DeepSeek."
                    await broadcast_reply({"type": "feed", "speaker": "SYSTEM", "text": msg_text}, CURRENT_PERSONA)

                # Route live questions before the simulator's keyword commands.
                elif is_live_news_query(cmd_text) or "switch to " in cmd_lower or any(p in cmd_lower for p in ["orion", "jarvis", "mentor", "alfred", "peni", "baymax", "cap"]):
                    ai_reply = await query_lm_studio(cmd_text, persona)
                    await send_persona_reply(ai_reply, persona)

                # 5. Nuclear Fault
                elif any(k in cmd_lower for k in ["rod", "reactivity", "nuclear fault", "overpower", "meltdown", "scram attack"]):
                    await send_loopback_modbus_fc16(10, [1085, 20, 3380])
                    msg_text = "CRITICAL: Unauthorized Modbus FC16 write to Registers 10-12! Rods withdrawn to 2.0%, Power surged to 108.5%, Temp at 338.0°C."
                    await broadcast_reply({
                        "type": "feed",
                        "speaker": "FAULT INJECTOR",
                        "text": msg_text
                    }, CURRENT_PERSONA)

                # 6. Nuclear Reactor Reset
                elif any(k in cmd_lower for k in ["reset reactor", "restore reactor", "reset scram", "restore nuclear"]):
                    await send_loopback_modbus_fc06(14, 1)
                    await BLACKBOARD.clear_resolved()
                    await BLACKBOARD.add_fact("NUCLEAR_RPS_STATE", "ARMED [1] - Nominal 100% thermal equilibrium.", "OPERATOR-RESTORE")
                    msg_text = "Modbus FC06 executed: RPS Interlock reset to ARMED. Control rods at 25.0%, Thermal Power nominal at 100.0%."
                    await broadcast_reply({
                        "type": "feed",
                        "speaker": CURRENT_PERSONA.upper(),
                        "text": msg_text
                    }, CURRENT_PERSONA)

                # 7. Grid Restoration
                elif any(k in cmd_lower for k in ["restore", "close breaker", "reset grid", "heal"]):
                    await send_loopback_modbus_fc06(4, 1)
                    await send_loopback_modbus_fc06(14, 1)
                    await BLACKBOARD.clear_resolved()
                    await BLACKBOARD.add_fact("BES_GRID_STATE", "CLOSED [1] - Nominal 500.0 kV / 60.00 Hz.", "OPERATOR-RESTORE")
                    msg_text = "Modbus FC06 executed: Grid Breaker and RPS restored to CLOSED and ARMED. Grid 500.0 kV at 60.00 Hz nominal."
                    await broadcast_reply({
                        "type": "feed",
                        "speaker": CURRENT_PERSONA.upper(),
                        "text": msg_text
                    }, CURRENT_PERSONA)

                # 8. Grid Sag Fault
                elif any(k in cmd_lower for k in ["inject", "attack", "fault", "daulr", "trip", "sag"]):
                    await send_loopback_modbus_fc16(2, [5780, 128])
                    msg_text = "CRITICAL: Injected 57.80 Hz Under-Frequency Sag and 128% load into Holding Registers 2 and 3."
                    await broadcast_reply({
                        "type": "feed",
                        "speaker": "FAULT INJECTOR",
                        "text": msg_text
                    }, CURRENT_PERSONA)

                # 8.5 Nmap Network & OT Asset Reconnaissance
                elif any(k in cmd_lower for k in ["scan network", "nmap", "discover devices", "probe modbus", "scan subnet"]):
                    if any(w in cmd_lower for w in ["subnet", "network", "lan", "devices"]):
                        target = "192.168.2.0/24"
                        mode = "sweep"
                    else:
                        ip_match = re.search(r"\b(?:\d{1,3}\.){3}\d{1,3}(?:/\d{1,2})?\b", cmd_text)
                        target = ip_match.group(0) if ip_match else "127.0.0.1"
                        mode = "ot"

                    await broadcast({
                        "type": "feed",
                        "speaker": "NMAP RECON",
                        "text": f"Initiating asynchronous Nmap {mode.upper()} scan on {target}..."
                    })

                    async def _run_and_report(t=target, m=mode):
                        report = await run_nmap_recon(t, m)
                        await broadcast_reply({
                            "type": "feed",
                            "speaker": CURRENT_PERSONA.upper(),
                            "text": report
                        }, CURRENT_PERSONA)

                    asyncio.create_task(_run_and_report())

                # 9. Conversational Intelligence & Grok / LM Studio Routing (With Dynamic Voice)
                else:
                    command_started_ns = time.perf_counter_ns()
                    ai_reply = await query_lm_studio(cmd_text, persona)
                    await send_persona_reply(ai_reply, persona, command_started_ns)

    except ConnectionClosed:
        pass
    finally:
        HUD_CLIENTS.discard(websocket)

async def main():
    print("==================================================================", flush=True)
    print("  ORION C2 // GROK SWARM + TRI-LLM + CAIRN BLACKBOARD (PORT 5020)", flush=True)
    print("  WebSocket C2 Hub: ws://127.0.0.1:8765", flush=True)
    print("==================================================================", flush=True)

    BLACKBOARD.subscribers.add(on_blackboard_event)

    grok_grid_bot = GrokWorkerBot(
        bot_id="GROK-GRID-DEFENDER",
        domain="GRID",
        mandate="Enforce NERC CIP bulk electric stability, diagnose Modbus FC16 under-frequency sags, and verify breaker reclosure conditions.",
        blackboard=BLACKBOARD
    )
    grok_nuc_bot = GrokWorkerBot(
        bot_id="GROK-NUCLEAR-SAFETY",
        domain="NUCLEAR",
        mandate="Enforce NRC 10 CFR 73.54 & IEEE 603 safety interlocks, verify Doppler reactivity feedback, and monitor post-SCRAM ANS-5.1 decay heat.",
        blackboard=BLACKBOARD
    )

    await refresh_lm_studio_models()

    # Start background tasks
    asyncio.create_task(physical_generator_and_nuclear_loop())
    asyncio.create_task(grok_grid_bot.run_loop())
    asyncio.create_task(grok_nuc_bot.run_loop())

    # Start Modbus TCP server and WebSocket C2 server concurrently
    server_modbus = await asyncio.start_server(handle_modbus_client, "127.0.0.1", 5020)
    
    async with server_modbus:
        async with serve(handle_ws_client, "127.0.0.1", 8765):
            print("[Orion C2]: All servers active and listening.", flush=True)
            await VOICE_ENGINE.warmup()
            VOICE_READY.set()
            await broadcast({"type": "tts_status", **VOICE_ENGINE.status()})
            await asyncio.Future()

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n[Orion Server]: Shutting down.", flush=True)
