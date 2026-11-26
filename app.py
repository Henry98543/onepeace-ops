import os, asyncio, hashlib, base64, json, random, struct

MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
waiting_room = None
used_names = set()
HTML_PATH = os.path.join(os.path.dirname(__file__), "brobro.html")

class Room:
    def __init__(self):
        self.players = {}
        self.bots = list()
        self.started = False
        self.timer = 5

def pack_frame(text):
    data = text.encode("utf-8")
    l = len(data)
    if l < 126:
        return struct.pack("!BB", 0x81, l) + data
    elif l < 65536:
        return struct.pack("!BBH", 0x81, 126, l) + data
    else:
        return struct.pack("!BBQ", 0x81, 127, l) + data

async def send_json(writer, obj):
    try:
        writer.write(pack_frame(json.dumps(obj)))
        await writer.drain()
    except:
        pass

async def broadcast(room, obj):
    for p in list(room.players.values()):
        await send_json(p.get("w"), obj)

async def countdown(room):
    global waiting_room
    while room.timer > 0 and not room.started and len(room.players) < 100:
        await asyncio.sleep(1)
        room.timer -= 1
        await broadcast(room, {"type": "wait", "timer": room.timer, "count": len(room.players)})
    if not room.started:
        room.started = True
        if waiting_room == room:
            waiting_room = None
        bot_count = max(0, 100 - len(room.players))
        room.bots = list(
            {"id": f"bot_{i}", "x": 5 + random.random() * 90, "y": 5 + random.random() * 35, "hp": 100, "sk": random.randint(0, 49)}
            for i in range(bot_count)
        )
        await broadcast(room, {"type": "start", "realPlayers": len(room.players), "bots": room.bots})

async def read_frame(reader):
    hdr = await reader.readexactly(2)
    b0 = bytearray(hdr).pop(0)
    b1 = bytearray(hdr).pop(1)
    if (b0 & 0x0F) == 8:
        return None
    masked = (b1 & 0x80) != 0
    length = b1 & 0x7F
    if length == 126:
        length = struct.unpack("!H", await reader.readexactly(2)).pop(0)
    elif length == 127:
        length = struct.unpack("!Q", await reader.readexactly(8)).pop(0)
    mask = await reader.readexactly(4) if masked else b"\x00\x00\x00\x00"
    payload = bytearray(await reader.readexactly(length))
    if masked:
        for i in range(length):
            m_byte = bytearray(mask).pop(i % 4)
            payload.insert(i, payload.pop(i) ^ m_byte)
    return payload.decode("utf-8", errors="ignore")

async def handle_client(reader, writer):
    global waiting_room
    pid = f"p_{random.randint(10000, 99999)}"
    room = None
    my_name_low = None
    try:
        req = b""
        while b"\r\n\r\n" not in req:
            chunk = await reader.read(1024)
            if not chunk:
                return
            req += chunk
        headers = req.decode("utf-8", errors="ignore")
        if "upgrade: websocket" not in headers.lower():
            with open(HTML_PATH, "rb") as f:
                body = f.read()
            resp = (
                "HTTP/1.1 200 OK\r\n"
                "Content-Type: text/html; charset=utf-8\r\n"
                f"Content-Length: {len(body)}\r\n"
                "Connection: close\r\n\r\n"
            ).encode("utf-8") + body
            writer.write(resp)
            await writer.drain()
            return
        key = ""
        for line in headers.split("\r\n"):
            if line.lower().startswith("sec-websocket-key:"):
                key = line.split(":", 1).pop().strip()
        accept = base64.b64encode(hashlib.sha1((key + MAGIC).encode()).digest()).decode()
        resp = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
        )
        writer.write(resp.encode())
        await writer.drain()
        while True:
            raw = await read_frame(reader)
            if raw is None:
                break
            data = json.loads(raw)
            t = data.get("type")
            if t == "join":
                raw_name = str(data.get("name", "")).strip()
                if not raw_name:
                    raw_name = "Spieler_" + pid.split("_").pop()
                low = raw_name.lower()
                if low in used_names:
                    await send_json(writer, {"type": "name_taken"})
                    continue
                used_names.add(low)
                my_name_low = low
                if waiting_room is None or waiting_room.started or len(waiting_room.players) >= 100:
                    waiting_room = Room()
                    asyncio.create_task(countdown(waiting_room))
                room = waiting_room
                room.players.update({pid: {"w": writer, "id": pid, "name": raw_name, "x": 2.5, "y": 2.5, "pa": 0.5, "hp": 100, "sk": data.get("sk", 0)}})
                await send_json(writer, {"type": "joined", "id": pid, "timer": room.timer})
            elif t == "move" and room and room.started:
                if pid in room.players:
                    p = room.players.get(pid)
                    p.update({"x": data.get("x"), "y": data.get("y"), "pa": data.get("pa"), "hp": data.get("hp")})
                    others = list(
                        {"id": oid, "name": op.get("name", ""), "x": op.get("x"), "y": op.get("y"), "pa": op.get("pa"), "sk": op.get("sk"), "hp": op.get("hp")}
                        for oid, op in room.players.items() if oid != pid and op.get("hp", 0) > 0
                    )
                    await send_json(writer, {"type": "state", "players": others})
            elif t == "hit" and room and room.started:
                tid = data.get("targetId")
                if tid in room.players:
                    target = room.players.get(tid)
                    new_hp = max(0, target.get("hp", 100) - data.get("dmg", 25))
                    target.update({"hp": new_hp})
                    await send_json(target.get("w"), {"type": "damaged", "dmg": data.get("dmg", 25), "hp": new_hp})
    except:
        pass
    finally:
        if my_name_low and my_name_low in used_names:
            used_names.discard(my_name_low)
        if room and pid in room.players:
            room.players.pop(pid, None)
        try:
            writer.close()
        except:
            pass

async def main():
    port = int(os.environ.get("PORT", 8080))
    srv = await asyncio.start_server(handle_client, "0.0.0.0", port)
    print(f"BROBRO Server mit Namens-Check läuft auf Port {port}")
    async with srv:
        await srv.serve_forever()

asyncio.run(main())
