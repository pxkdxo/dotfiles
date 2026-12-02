-- Connections to the shared MCP proxy that setup-mcp.sh installs.
local M = {}

local root = vim.fs.joinpath(vim.fs.dirname(vim.fn.stdpath("config")), "mcp-shared")
local python = root .. "/.venv/bin/python"
local connections = vim.fs.joinpath(vim.fs.dirname(vim.fn.stdpath("state")), "mcp-shared", "connections.json")
local acp_servers

--- Whether setup-mcp.sh has installed the runtime and generated connections; warns when not.
function M.available()
  if vim.fn.executable(python) == 1 and vim.fn.filereadable(connections) == 1 then
    return true
  end
  vim.schedule(function()
    vim.notify("Shared MCP: run ~/.local/etc/setup-mcp.sh", vim.log.levels.WARN)
  end)
  return false
end

--- Loopback proxy endpoints for mcp-client.nvim. They carry no credentials.
function M.local_servers()
  local servers = {}
  local data = vim.json.decode(table.concat(vim.fn.readfile(connections), "\n"))
  for name, spec in pairs(data.mcpServers) do
    if spec.url:match("^http://127%.0%.0%.1:") then
      servers[name] = { url = spec.url }
    end
  end
  return servers
end

--- Every endpoint as ACP session `mcpServers`, with hosted headers resolved from ~/.env.
--- Empty, with a warning, when the credentials cannot be resolved.
function M.acp_servers()
  if not acp_servers then
    local command = {
      python, root .. "/src/resolve.py",
      "--connections", connections,
      "--env-file", vim.fn.expand("~/.env"),
      "acp",
    }
    local result = vim.system(command, { text = true }):wait(10000)
    if result.code == 0 then
      acp_servers = vim.json.decode(result.stdout)
    else
      acp_servers = {}
      vim.notify("Shared MCP credentials unavailable; check ~/.env", vim.log.levels.WARN)
    end
  end
  return vim.deepcopy(acp_servers)
end

return M
