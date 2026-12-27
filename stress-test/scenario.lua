-- Scenari di carico per wrk e wrk2.
-- Uso: wrk ... -s scenario.lua $URL -- <predict|panel|login|mix>
local token = os.getenv("TOKEN") or error("variabile TOKEN mancante")
local f = assert(io.open("payload.json"), "payload.json non trovato")
local payload = f:read("*a")
f:close()

local pool = {}

function init(args)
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
