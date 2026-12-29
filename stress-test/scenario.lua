-- Scenari di carico per wrk e wrk2.
-- Uso: wrk ... -s scenario.lua $URL -- <predict|panel|login|mix>
local token = os.getenv("TOKEN") or error("variabile TOKEN mancante")
local f = assert(io.open("payload.json"), "payload.json non trovato")
local payload = f:read("*a")
f:close()

local pool = {}
local threads = {}

function setup(thread)
  threads[#threads + 1] = thread
end

function init(args)
  codes = {}  -- globale: letta da done() con thread:get
  local bearer = "Bearer " .. token
  local req = {
    predict = wrk.format("POST", "/api/predict",
      { ["Authorization"] = bearer, ["Content-Type"] = "application/json" }, payload),
    panel = wrk.format("GET", "/neurologist", { ["Authorization"] = bearer }),
    login = wrk.format("GET", "/login"),
  }
  -- composizione di ogni scenario: quante richieste su 10
  local mixes = {
    predict = { predict = 10 },
    panel   = { panel = 10 },
    login   = { login = 10 },
    mix     = { predict = 5, panel = 4, login = 1 },
  }
  local mix = mixes[args[1] or "mix"] or error("scenario sconosciuto: " .. tostring(args[1]))
  for name, weight in pairs(mix) do
    for _ = 1, weight do pool[#pool + 1] = req[name] end
  end
  math.randomseed(os.time())
end

function request()
  return pool[math.random(#pool)]
end

function response(status)
  if status >= 400 then codes[status] = (codes[status] or 0) + 1 end
end

function done()
  local total = {}
  for _, thread in ipairs(threads) do
    for status, n in pairs(thread:get("codes")) do
      total[status] = (total[status] or 0) + n
    end
  end
  for status, n in pairs(total) do
    io.write(string.format("HTTP %d: %d\n", status, n))
  end
end
