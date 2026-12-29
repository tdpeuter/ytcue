-- Auto-launches ytcue-live when mpv loads a YouTube URL.
-- Configure via script-opts/ytcue.conf.

local mp = require("mp")
local options = require("mp.options")

local opts = {
    executable = "ytcue-live",
    sink = "auto",
    comments = true,
    format = "auto",
    extract_feat = false,
}
options.read_options(opts, "ytcue")

local is_windows = package.config:sub(1, 1) == "\\"
local created_ipc = false
local live_running = false
local ipc_path = mp.get_property("input-ipc-server")

local function ensure_ipc_server()
    if ipc_path and ipc_path ~= "" then
        return ipc_path
    end

    local pid = mp.get_property("pid") or tostring(math.random(100000, 999999))
    if is_windows then
        ipc_path = "\\\\.\\pipe\\ytcue-mpv-" .. pid
    else
        local tmpdir = os.getenv("TMPDIR") or "/tmp"
        ipc_path = tmpdir:gsub("/+$", "") .. "/ytcue-mpv-" .. pid .. ".sock"
    end

    mp.set_property("input-ipc-server", ipc_path)
    created_ipc = true
    return ipc_path
end

local function is_youtube_url(path)
    if not path or path == "" then
        return false
    end
    local normalized = path:gsub("^ytdl://", "")
    return normalized:match("youtube%.com/watch") ~= nil
        or normalized:match("youtube%.com/live/") ~= nil
        or normalized:match("youtu%.be/") ~= nil
end

local function start_ytcue_live()
    if live_running then
        return
    end

    local path = mp.get_property("path")
    if not is_youtube_url(path) then
        return
    end

    local socket = ensure_ipc_server()
    local args = {
        opts.executable,
        "--ipc",
        socket,
        "--sink",
        opts.sink,
        "--format",
        opts.format,
    }
    if not opts.comments then
        table.insert(args, "--no-comments")
    end
    if opts.extract_feat then
        table.insert(args, "--extract-feat")
    end

    live_running = true
    mp.command_native_async({
        name = "subprocess",
        args = args,
        playback_only = false,
        capture_stdout = false,
        capture_stderr = false,
    }, function(success, result, err)
        live_running = false
        if not success then
            mp.msg.warn("ytcue-live exited: " .. tostring(err or (result and result.error_string)))
        end
    end)
end

ensure_ipc_server()
mp.register_event("file-loaded", start_ytcue_live)

mp.register_event("shutdown", function()
    if created_ipc and not is_windows and ipc_path and ipc_path ~= "" then
        os.remove(ipc_path)
    end
end)
