-- Wireshark dissector for ABRP, the Agent Border Routing Protocol.
-- PROJECT_SPEC.md has the format (Section 3) and the field names (Section 7.4).
-- Runs on Lua 5.2 (Wireshark 4.2) and on Lua 5.4 (Wireshark 4.6).

local PORT = 61179
local MAGIC = 0x4142
local HEADER = 8
local MAX_LENGTH = 16384
local MAX_HOPS = 16

local TYPES = { [1] = "OPEN", [2] = "UPDATE", [3] = "NOTIFICATION", [4] = "KEEPALIVE" }
local ROLES = { [0] = "provider", [3] = "customer", [4] = "peer" }
local DIRECTIONS = { [0] = "up", [1] = "lateral", [2] = "down" }
local ATTRIBUTES = { "ORIGIN", "PATH", "GRANT" }

local abrp = Proto("abrp", "Agent Border Routing Protocol")

local field = {
  magic = ProtoField.uint16("abrp.magic", "Magic", base.HEX),
  version = ProtoField.uint8("abrp.version", "Version"),
  type = ProtoField.uint8("abrp.type", "Type", base.DEC, TYPES),
  length = ProtoField.uint16("abrp.length", "Length"),

  hold_time = ProtoField.uint16("abrp.open.hold_time", "Hold time in seconds"),
  role = ProtoField.uint8("abrp.open.role", "Role of the sender", base.DEC, ROLES),
  boot_id = ProtoField.bytes("abrp.open.boot_id", "Boot ID"),
  open_domain = ProtoField.string("abrp.open.domain", "Domain", base.ASCII),

  withdrawn = ProtoField.string("abrp.update.withdrawn", "Withdrawn", base.ASCII),
  capability = ProtoField.string("abrp.update.capability", "Capability", base.ASCII),
  eor = ProtoField.bool("abrp.update.eor", "End-of-RIB"),

  critical = ProtoField.bool("abrp.attr.critical", "Critical", 8, nil, 0x80),
  attribute = ProtoField.uint8("abrp.attr.type", "Type", base.DEC, ATTRIBUTES),
  attribute_length = ProtoField.uint16("abrp.attr.length", "Length"),

  issued = ProtoField.uint64("abrp.origin.issued", "Issued, in ms since 1970"),
  lifetime = ProtoField.uint16("abrp.origin.lifetime", "Lifetime in seconds"),
  safe = ProtoField.bool("abrp.origin.safe", "Safe to repeat", 8, nil, 0x01),
  card_digest = ProtoField.bytes("abrp.origin.card_digest", "Card digest"),

  path_domain = ProtoField.string("abrp.path.domain", "Domain", base.ASCII),
  direction = ProtoField.uint8("abrp.path.direction", "Sent", base.DEC, DIRECTIONS),
  key_id = ProtoField.bytes("abrp.path.key_id", "Key ID"),
  signature = ProtoField.bytes("abrp.path.signature", "Signature"),

  namespace = ProtoField.string("abrp.grant.namespace", "Namespace", base.ASCII),
  prefix = ProtoField.string("abrp.grant.prefix", "Prefix", base.ASCII),
  max_extra = ProtoField.uint8("abrp.grant.max_extra", "Extra labels allowed"),
  grant_origin = ProtoField.string("abrp.grant.origin", "Origin", base.ASCII),

  code = ProtoField.uint8("abrp.notification.code", "Code"),
  subcode = ProtoField.uint8("abrp.notification.subcode", "Subcode"),
  text = ProtoField.string("abrp.notification.text", "Text", base.UNICODE),
}
abrp.fields = field

local malformed =
  ProtoExpert.new("abrp.malformed", "Malformed", expert.group.MALFORMED, expert.severity.ERROR)
abrp.experts = { malformed }

-- The first thing that does not fit ends the message. dissect_message catches the table.
local function fail(why)
  error({ why = why })
end

-- A cursor over one part of a message. It cannot leave its part.
local Part = {}
Part.__index = Part

local function part_of(tvb, from, to)
  return setmetatable({ tvb = tvb, at = from, to = to }, Part)
end

function Part:take(count, what)
  if self.at + count > self.to then
    fail(what .. " is cut off")
  end
  local range = self.tvb(self.at, count)
  self.at = self.at + count
  return range
end

-- One length octet, then that many octets
function Part:lp8(what)
  local length = self:take(1, what):uint()
  return self:take(length, what)
end

-- The next octets as a part of their own
function Part:split(count, what)
  self:take(count, what)
  return part_of(self.tvb, self.at - count, self.at)
end

function Part:done()
  return self.at == self.to
end

function Part:must_be_done(what)
  if not self:done() then
    fail("octets left over after " .. what)
  end
end

-- How many labels a name has, or 0 if one of them breaks the grammar of Section 3.2
local function labels(name)
  local count = 0
  for label in (name .. "."):gmatch("([^.]*)%.") do
    local good = label:match("^[a-z0-9]$") or label:match("^[a-z0-9][a-z0-9%-]*[a-z0-9]$")
    if not good or #label > 63 then
      return 0
    end
    count = count + 1
  end
  return count
end

local function is_domain(name)
  return #name <= 253 and labels(name) >= 2
end

local function is_capability(name)
  local namespace, rest = name:match("^([^/]*)/(.*)$")
  if not namespace or #name > 255 or not is_domain(namespace) then
    return false
  end
  local count = labels(rest)
  return count >= 1 and count <= 8
end

local function add_domain(tree, which, range)
  tree:add(which, range)
  if not is_domain(range:raw()) then
    fail("not a domain name")
  end
  return range:raw()
end

local function add_capability(tree, which, range)
  tree:add(which, range)
  if not is_capability(range:raw()) then
    fail("not a capability name")
  end
  return range:raw()
end

local function utc(seconds)
  if seconds > 253402300799 then -- the end of the year 9999
    return "after the year 9999"
  end
  return os.date("!%Y-%m-%d %H:%M:%S UTC", seconds)
end

-- The bodies. Each one returns the text for the Info column.

local function read_open(at, tree)
  local hold_time = at:take(2, "OPEN")
  tree:add(field.hold_time, hold_time)
  local role = at:take(1, "OPEN")
  tree:add(field.role, role)
  at:take(1, "OPEN")
  tree:add(field.boot_id, at:take(8, "OPEN"))
  local domain = add_domain(tree, field.open_domain, at:lp8("domain"))
  local size = at:take(2, "OPEN"):uint()
  local parameters = at:split(size, "parameter list")
  while not parameters:done() do
    local kind = parameters:take(1, "parameter"):uint()
    local value = parameters:lp8("parameter")
    tree:add(value, ("Parameter %d: %s"):format(kind, value:string()))
  end
  at:must_be_done("the parameters")
  local name = ROLES[role:uint()] or ("unknown role " .. role:uint())
  return ("OPEN %s, %s, hold time %d s"):format(domain, name, hold_time:uint())
end

local function read_origin(at, tree)
  local issued = at:take(8, "ORIGIN")
  local seconds = (issued:uint64() / 1000):tonumber()
  tree:add(field.issued, issued):append_text(" (" .. utc(seconds) .. ")")
  local lifetime = at:take(2, "ORIGIN")
  tree:add(field.lifetime, lifetime)
  if lifetime:uint() < 10 or lifetime:uint() > 3600 then
    fail("lifetime out of range")
  end
  tree:add(field.safe, at:take(1, "ORIGIN"))
  at:take(1, "ORIGIN")
  tree:add(field.card_digest, at:take(32, "ORIGIN"))
end

-- Returns the domains, the nearest one first. On the wire the origin comes first.
local function read_path(at, tree)
  local count = at:take(1, "PATH"):uint()
  if count < 1 or count > MAX_HOPS then
    fail("hop count out of range")
  end
  local nearest_first = {}
  for number = 1, count do
    local start = at.at
    local domain = at:lp8("hop")
    local direction = at:take(1, "hop")
    local key_id = at:take(8, "hop")
    local signature = at:take(64, "hop")
    local hop = tree:add(at.tvb(start, at.at - start), ("Hop %d"):format(number))
    local name = add_domain(hop, field.path_domain, domain)
    hop:add(field.direction, direction)
    hop:add(field.key_id, key_id)
    hop:add(field.signature, signature)
    if not DIRECTIONS[direction:uint()] then
      fail("unknown direction " .. direction:uint())
    end
    hop:append_text((": %s %s"):format(name, DIRECTIONS[direction:uint()]))
    table.insert(nearest_first, 1, name)
  end
  return nearest_first
end

local function read_grant(at, tree)
  local version = at:take(1, "GRANT"):uint()
  local algorithm = at:take(1, "GRANT"):uint()
  if version ~= 1 or algorithm ~= 1 then
    fail("unknown version or algorithm of the grant")
  end
  local key_id = at:take(8, "GRANT")
  tree:add(key_id, "Key ID: " .. tostring(key_id:bytes()):lower())
  local serial = at:take(8, "GRANT")
  tree:add(serial, "Serial: " .. tostring(serial:uint64()))
  for _, name in ipairs({ "Valid from", "Valid until" }) do
    local time = at:take(8, "GRANT")
    tree:add(time, name .. ": " .. utc(time:uint64():tonumber()))
  end
  local namespace = add_domain(tree, field.namespace, at:lp8("namespace"))
  local prefix = at:lp8("prefix")
  tree:add(field.prefix, prefix)
  if prefix:len() > 0 and not is_capability(namespace .. "/" .. prefix:raw()) then
    fail("not a capability name")
  end
  tree:add(field.max_extra, at:take(1, "GRANT"))
  add_domain(tree, field.grant_origin, at:lp8("origin"))
  tree:add(at:take(64, "GRANT"), "Signature")
end

local READERS = { read_origin, read_path, read_grant }

-- Returns the path.
local function read_attributes(at, tree)
  local seen, path = {}, nil
  while not at:done() do
    local start = at.at
    local flags = at:take(1, "attribute")
    local kind = at:take(1, "attribute")
    local size = at:take(2, "attribute")
    local value = at:split(size:uint(), "attribute")
    local name = ATTRIBUTES[kind:uint()]
    local node = tree:add(at.tvb(start, at.at - start), name or "Unknown attribute")
    node:add(field.critical, flags)
    node:add(field.attribute, kind)
    node:add(field.attribute_length, size)
    if name then
      if seen[name] then
        fail(name .. " appears twice")
      end
      seen[name] = true
      path = READERS[kind:uint()](value, node) or path
      value:must_be_done(name)
    elseif flags:uint() >= 0x80 then
      fail("unknown critical attribute " .. kind:uint())
    end
  end
  for _, name in ipairs(ATTRIBUTES) do
    if not seen[name] then
      fail(name .. " missing")
    end
  end
  return path
end

local function read_update(at, tree)
  local info = "UPDATE"
  local size = at:take(2, "UPDATE"):uint()
  local list = at:split(size, "withdrawn list")
  while not list:done() do
    local name = add_capability(tree, field.withdrawn, list:lp8("withdrawn capability"))
    info = info .. " withdraw " .. name
  end
  local announced = at:lp8("capability")
  if announced:len() > 0 then
    local name = add_capability(tree, field.capability, announced)
    local path = read_attributes(at, tree)
    return ("%s %s path [%s]"):format(info, name, table.concat(path, " "))
  end
  at:must_be_done("an UPDATE that announces nothing")
  if size == 0 then
    tree:add(field.eor, true):set_generated()
    info = info .. " End-of-RIB"
  end
  return info
end

local function read_notification(at, tree)
  local code = at:take(1, "NOTIFICATION")
  tree:add(field.code, code)
  local subcode = at:take(1, "NOTIFICATION")
  tree:add(field.subcode, subcode)
  local text = at:take(at.to - at.at, "NOTIFICATION")
  tree:add(field.text, text)
  return ("NOTIFICATION %d/%d %s"):format(code:uint(), subcode:uint(), text:string(ENC_UTF_8))
end

local function read_keepalive(at)
  at:must_be_done("the header of a KEEPALIVE")
  return "KEEPALIVE"
end

local BODIES = { read_open, read_update, read_notification, read_keepalive }

local function read_message(at, tree)
  local magic = at:take(2, "header")
  tree:add(field.magic, magic)
  local version = at:take(1, "header")
  tree:add(field.version, version)
  local kind = at:take(1, "header")
  tree:add(field.type, kind)
  local length = at:take(2, "header")
  tree:add(field.length, length)
  at:take(2, "header")
  if magic:uint() ~= MAGIC then
    fail("bad magic")
  elseif version:uint() ~= 1 then
    fail("unsupported version " .. version:uint())
  elseif length:uint() < HEADER or length:uint() > MAX_LENGTH then
    fail("bad length " .. length:uint())
  elseif not TYPES[kind:uint()] then
    fail("unknown type " .. kind:uint())
  end
  return BODIES[kind:uint()](at, tree)
end

local function dissect_message(tvb, pinfo, root)
  local tree = root:add(abrp, tvb())
  local fits, info = pcall(read_message, part_of(tvb, 0, tvb:len()), tree)
  if not fits then
    if type(info) ~= "table" then
      error(info, 0) -- a mistake in this file, Wireshark shows it as a Lua error
    end
    tree:add_proto_expert_info(malformed, info.why)
    info = ("%s [malformed: %s]"):format(TYPES[tvb(3, 1):uint()] or "ABRP", info.why)
  end
  tree:append_text(", " .. info)
  if pinfo.private.abrp_info then
    info = ", " .. info
  end
  pinfo.private.abrp_info = "yes"
  pinfo.cols.info:append(info)
  pinfo.cols.info:fence()
  return tvb:len()
end

local function message_length(tvb, _, offset)
  local length = tvb(offset + 4, 2):uint()
  if tvb(offset, 2):uint() ~= MAGIC or length < HEADER or length > MAX_LENGTH then
    return tvb:len() - offset -- not a message: show it now, do not wait for more of it
  end
  return length
end

function abrp.dissector(tvb, pinfo, tree)
  pinfo.cols.protocol = "ABRP"
  pinfo.cols.info:clear()
  dissect_tcp_pdus(tvb, tree, HEADER, message_length, dissect_message)
  return tvb:len()
end

DissectorTable.get("tls.port"):add(PORT, abrp)
-- Only for Decode As. On tcp.port itself we would get the encrypted stream before TLS does.
DissectorTable.get("tcp.port"):add_for_decode_as(abrp)
