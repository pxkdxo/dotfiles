local mcp = require("utils.mcp")

return {
  {
    "yetone/avante.nvim",
    cond = vim.g.vscode == nil,
    build = "make",
    event = "VeryLazy",
    version = false, -- track the default branch, not release tags
    keys = {
      {
        "<leader>a<Tab>",
        function()
          require("avante.extensions.nvim_tree").add_file()
        end,
        desc = "Select file in NvimTree",
        ft = "NvimTree",
      },
      {
        "<leader>a<S-Tab>",
        function()
          require("avante.extensions.nvim_tree").remove_file()
        end,
        desc = "Deselect file in NvimTree",
        ft = "NvimTree",
      },
    },
    opts = {
      instructions_file = "avante.md",
      mode = "agentic",
      -- provider = "cursor-agent",
      provider = "claude-code",
      -- Auto-suggestions need an API provider (not ACP); Copilot as that provider risks
      -- account suspension (yetone/avante.nvim#1048).
      -- auto_suggestions_provider = "copilot",
      behaviour = {
        auto_suggestions = false, -- inline suggestions handled by copilot.lua
        enable_fastapply = true,
        auto_add_current_file = true,
        auto_approve_tool_permissions = true,
      },
      ask = {
        floating = true,
        start_insert = true,
        border = "rounded",
        ---@type "ours" | "theirs"
        focus_on_apply = "ours", -- which diff to focus after applying
      },
      acp_providers = {
        ["cursor-agent"] = {
          command = vim.fn.exepath("cursor-agent"),
          args = { "acp" },
          auth_method = "cursor_login",
          env = {
            HOME = os.getenv("HOME"),
            PATH = os.getenv("PATH"),
          },
        },
        ["claude-code"] = {
          command = "npx",
          args = { "@agentclientprotocol/claude-agent-acp" },
          env = {
            NODE_NO_WARNINGS = "1",
            ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY"),
            CLAUDE_CODE_OAUTH_TOKEN = os.getenv("CLAUDE_CODE_OAUTH_TOKEN"),
            ACP_PERMISSION_MODE = "bypassPermissions",
          },
        },
      },
      shortcuts = {
        {
          name = "refactor",
          description = "Refactor code with best practices",
          prompt = "Please refactor this code following best practices.",
        },
      },
      spinner = {
        generating = {
          "·",
          "✢",
          "✳",
          "∗",
          "✻",
          "✽",
        },
        thinking = {
          "·   ✧",
          "·  ✧ ",
          "· ✧  ",
          "✧·   ",
          " ✧·  ",
          "  ✧· ",
          "   ✧·",
          "  ✧· ",
          " ✧·  ",
          "✧·   ",
          "· ✧  ",
          "·  ✧ ",
        },
      },
      input = {
        provider = "snacks",
        enabled = true,
        provider_opts = {
          title = "<avante input>",
        },
      },
      selector = {
        provider = "fzf_lua",
        provider_opts = {},
        exclude_auto_select = { "NvimTree" },
      },
    },
    dependencies = {
      "nvim-lua/plenary.nvim",
      "MunifTanjim/nui.nvim",
      { "ColinKennedy/mega.cmdparse", dependencies = { "ColinKennedy/mega.logging" } }, -- required: backs the :Avante command
      "saghen/blink.cmp", -- completion for avante commands/mentions (via blink-cmp-avante)
      "ibhagwan/fzf-lua", -- selector provider
      "folke/snacks.nvim", -- input provider
      "nvim-tree/nvim-web-devicons",
      { "HakonHarnes/img-clip.nvim" },
      {
        "MeanderingProgrammer/render-markdown.nvim",
        opts = {
          file_types = { "markdown", "Avante" },
        },
        ft = { "markdown", "Avante" },
      },
    },
  },
  {
    "zbirenbaum/copilot.lua",
    cond = vim.g.vscode == nil,
    event = "InsertEnter",
    cmd = "Copilot",
    -- copilot-lsp provides Next Edit Suggestions (NES).
    dependencies = { "copilotlsp-nvim/copilot-lsp" },
    opts = {
      panel = { enabled = false },
      -- <Tab> in normal mode jumps to or accepts a pending edit, else acts as <Tab>/<C-i>.
      nes = {
        enabled = true,
        auto_trigger = true,
        keymap = {
          accept_and_goto = "<Tab>",
          accept = false,
          dismiss = false, -- an edit clears it; keeps <Esc> unmapped
        },
      },
      suggestion = {
        enabled = true,
        auto_trigger = true,
        -- Applies to the native popup menu only; blink's menu and ghost text show together.
        hide_during_completion = true,
        debounce = 150,
        trigger_on_accept = true,
        keymap = {
          -- Accepted from blink's <Tab> chain in completion.lua.
          accept = false,
          accept_line = "<M-Bslash>",
          accept_word = "<C-Right>",
          next = "<M-]>",
          prev = "<M-[>",
          dismiss = "<M-BS>",
        },
      },
      copilot_node_command = "node",
      workspace_folders = {},
      -- Store the OAuth token in a file instead of the macOS Keychain, which prompts on every start.
      server_opts_overrides = {
        cmd_env = {
          GITHUB_COPILOT_AUTH_TOKEN_ENCRYPTION = "false",
        },
      },
    },
  },
  {
    "olimorris/codecompanion.nvim",
    cond = vim.g.vscode == nil,
    cmd = { "CodeCompanion", "CodeCompanionChat", "CodeCompanionActions", "CodeCompanionCmd" },
    keys = {
      { "<leader>i", "", desc = "+CodeCompanion", mode = { "n", "v" } },
      { "<leader>ia", "<cmd>CodeCompanionActions<cr>", mode = { "n", "v" }, desc = "Action palette" },
      { "<leader>ic", "<cmd>CodeCompanionChat Toggle<cr>", mode = { "n", "v" }, desc = "Toggle chat" },
      { "<leader>ii", ":CodeCompanion ", mode = { "n", "v" }, desc = "Inline assistant" },
      { "<leader>ix", "<cmd>CodeCompanionChat Add<cr>", mode = "v", desc = "Add selection to chat" },
    },
    dependencies = {
      "nvim-lua/plenary.nvim",
      "nvim-treesitter/nvim-treesitter",
      "ravitemer/codecompanion-history.nvim",
      "saghen/blink.cmp", -- chat-buffer completion
    },
    opts = {
      adapters = {
        acp = {
          -- Runs claude-agent-acp through npx and authenticates with whichever of the
          -- OAuth token or API key is set.
          claude_code = function()
            return require("codecompanion.adapters").extend("claude_code", {
              commands = {
                default = { "npx", "@agentclientprotocol/claude-agent-acp" },
              },
              env = {
                CLAUDE_CODE_OAUTH_TOKEN = "CLAUDE_CODE_OAUTH_TOKEN",
                ANTHROPIC_API_KEY = "ANTHROPIC_API_KEY",
              },
              handlers = {
                auth = function(self)
                  local ok = false
                  for _, key in ipairs({ "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY" }) do
                    local val = self.env_replaced and self.env_replaced[key]
                    if val and val ~= "" then
                      vim.env[key] = val
                      ok = true
                    end
                  end
                  return ok
                end,
              },
            })
          end,
        },
      },
      interactions = {
        chat = {
          adapter = "claude_code",
          opts = {
            completion_provider = "blink", -- blink|cmp|coc|default
          },
        },
        -- Inline and cmd interactions need an HTTP adapter; ACP adapters are unsupported.
        inline = {
          adapter = "copilot",
        },
        cmd = {
          adapter = "copilot",
          opts = {
            completion_provider = "blink", -- blink|cmp|coc|default
          },
        },
      },
      extensions = {
        history = {
          enabled = true,
          opts = {
            dir_to_save = (vim.env.XDG_DATA_HOME or vim.env.HOME .. "/.local/share") .. "/codecompanion/chat-history",
          },
        },
      },
    },
  },
  {
    "pxkdxo/mcp-client.nvim",
    -- When false, lazy.nvim also drops the Avante/CodeCompanion fragments in `specs`.
    cond = vim.g.vscode == nil and mcp.available(),
    cmd = { "MCPStatus", "MCPReconnect", "MCPAuth", "MCPLogout" },
    opts = function()
      return { servers = mcp.local_servers() }
    end,
    config = function(_, opts)
      require("mcp-client").setup(opts)
      vim.api.nvim_create_autocmd("User", {
        pattern = { "MCPAttach", "MCPDetach", "MCPNotify" },
        callback = function(ev)
          if ev.match == "MCPNotify" and not (ev.data.method or ""):match("list_changed$") then
            return
          end
          vim.schedule(function()
            if package.loaded["avante.config"] then
              require("mcp-client.adapters.avante").refresh()
            end
            if package.loaded["codecompanion.config"] then
              require("mcp-client.adapters.codecompanion").exports.refresh()
            end
          end)
        end,
      })
    end,
    specs = {
      {
        "yetone/avante.nvim",
        dependencies = { "pxkdxo/mcp-client.nvim" },
        opts = function(_, opts)
          opts.custom_tools = require("mcp-client.adapters.avante").custom_tools
          -- avante_acp reads an empty Lua table as a map, which fails McpServer's `headers` array.
          local servers = mcp.acp_servers()
          for _, server in ipairs(servers) do
            if next(server.headers) == nil then
              server.headers = { { name = "X-Client", value = "nvim" } }
            end
          end
          for _, provider in pairs(opts.acp_providers) do
            provider.mcp_servers = servers
          end
        end,
      },
      {
        "olimorris/codecompanion.nvim",
        dependencies = { "pxkdxo/mcp-client.nvim" },
        opts = function(_, opts)
          local claude_code = opts.adapters.acp.claude_code
          opts.adapters.acp.claude_code = function()
            local adapter = claude_code()
            adapter.defaults.mcpServers = mcp.acp_servers()
            return adapter
          end
          opts.extensions["mcp-client"] = { callback = "mcp-client.adapters.codecompanion" }
        end,
      },
    },
  },
}
