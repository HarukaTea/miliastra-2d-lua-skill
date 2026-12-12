"""Run Lua CLI chunks in a dedicated Python process using the bundled Lua 5.3 DLL."""
import ctypes as C
import os
import re
from pathlib import Path
import struct
import sys


LuaFunction = C.CFUNCTYPE(C.c_int, C.c_void_p)
_SETJMP_SHIMS = {}


def _compat_legacy_setjmp(module_base):
    """Match lua.exe (PE subsystem 5.2) by passing Frame=0 to msvcrt!_setjmp.

    The 2015 MinGW lua53.dll was built without x64 .pdata unwind tables. Under a
    subsystem >= 6.0 host like python.exe, msvcrt!_setjmp stores rdx (Frame) in
    jmp_buf, causing longjmp -> RtlUnwindEx to abort on Lua pcall/syntax errors.
    Zeroing edx before jumping to msvcrt!_setjmp restores direct register longjmp
    without modifying any binary on disk.
    """
    if os.name != "nt" or C.sizeof(C.c_void_p) != 8 or not module_base or module_base in _SETJMP_SHIMS:
        return
    kernel32 = C.WinDLL("kernel32", use_last_error=True)
    kernel32.GetModuleHandleW.argtypes = [C.c_wchar_p]
    kernel32.GetModuleHandleW.restype = C.c_void_p
    kernel32.GetProcAddress.argtypes = [C.c_void_p, C.c_char_p]
    kernel32.GetProcAddress.restype = C.c_void_p
    kernel32.VirtualAlloc.argtypes = [C.c_void_p, C.c_size_t, C.c_uint32, C.c_uint32]
    kernel32.VirtualAlloc.restype = C.c_void_p
    kernel32.VirtualProtect.argtypes = [C.c_void_p, C.c_size_t, C.c_uint32, C.POINTER(C.c_uint32)]
    kernel32.VirtualProtect.restype = C.c_int

    msvcrt = kernel32.GetModuleHandleW("msvcrt.dll")
    targets = {
        addr for name in (b"_setjmp", b"setjmp")
        if msvcrt and (addr := kernel32.GetProcAddress(msvcrt, name))
    }
    if not targets:
        return
    real_setjmp = kernel32.GetProcAddress(msvcrt, b"_setjmp") or next(iter(targets))
    stub = kernel32.VirtualAlloc(None, 64, 0x3000, 0x04)  # MEM_COMMIT|MEM_RESERVE, PAGE_READWRITE
    if not stub:
        return
    code = b"\x31\xd2\x48\xb8" + struct.pack("<Q", real_setjmp) + b"\xff\xe0"
    C.memmove(stub, code, len(code))
    old = C.c_uint32()
    if not kernel32.VirtualProtect(stub, 64, 0x20, C.byref(old)):  # W^X: PAGE_EXECUTE_READ
        return

    pe_offset = C.c_uint32.from_address(module_base + 0x3C).value
    import_rva = C.c_uint32.from_address(module_base + pe_offset + 24 + 112 + 8).value
    if not import_rva:
        return
    desc = module_base + import_rva
    while True:
        first_thunk = C.c_uint32.from_address(desc + 16).value
        if not first_thunk:
            break
        thunk = module_base + first_thunk
        while True:
            value = C.c_uint64.from_address(thunk).value
            if not value:
                break
            if value in targets and kernel32.VirtualProtect(thunk, 8, 0x04, C.byref(old)):
                C.c_uint64.from_address(thunk).value = stub
                kernel32.VirtualProtect(thunk, 8, old.value, C.byref(old))
            thunk += 8
        desc += 20
    _SETJMP_SHIMS[module_base] = stub


class LuaStream(C.Structure):
    """Lua 5.3's public luaL_Stream layout for standard file handles."""
    _fields_ = [("file", C.c_void_p), ("close", LuaFunction)]


def register_wide_open(lua, state):
    # FILE* must belong to the same CRT that the bundled Lua I/O library uses.
    crt = C.CDLL("msvcrt.dll")
    crt._wfopen.argtypes = [C.c_wchar_p, C.c_wchar_p]
    crt._wfopen.restype = C.c_void_p
    crt.fclose.argtypes = [C.c_void_p]
    crt.fclose.restype = C.c_int

    @LuaFunction
    def close_file(thread):
        stream = lua.luaL_testudata(thread, 1, b"FILE*")
        return lua.luaL_fileresult(thread, crt.fclose(stream.contents.file) == 0, None)

    @LuaFunction
    def open_file(thread):
        name_ptr = lua.lua_tolstring(thread, 1, None)
        mode_ptr = lua.lua_tolstring(thread, 2, None)
        if not name_ptr or not mode_ptr:
            return 0
        raw, mode = C.string_at(name_ptr), C.string_at(mode_ptr)
        if not re.fullmatch(rb"[rwa](?:\+?b*|b+\+)", mode):
            return 0
        try:
            filename = raw.decode("utf-8")
        except UnicodeDecodeError:
            try:
                filename = raw.decode("mbcs")
            except UnicodeDecodeError:
                lua.lua_pushnil(thread)
                message = b"filename cannot be decoded as UTF-8 or the Windows code page"
                lua.lua_pushlstring(thread, message, len(message))
                return 2
        stream = lua.lua_newuserdata(thread, C.sizeof(LuaStream))
        stream.contents.file = None
        stream.contents.close = LuaFunction()
        lua.luaL_setmetatable(thread, b"FILE*")
        file = crt._wfopen(filename, mode.decode("ascii"))
        if not file:
            return lua.luaL_fileresult(thread, 0, raw)
        stream.contents.file = file
        stream.contents.close = close_file
        return 1

    lua.lua_pushcclosure(state, open_file, 0)
    lua.lua_setglobal(state, b"_host_wide_open")
    return open_file, close_file


def open_library():
    lua = C.CDLL(str(Path(__file__).resolve().parent / "bin" / "lua53.dll"))
    _compat_legacy_setjmp(lua._handle)
    state, string, integer, size = C.c_void_p, C.c_char_p, C.c_int, C.c_size_t
    signatures = {
        "luaL_newstate": (state,),
        "luaL_openlibs": (None, state),
        "lua_close": (None, state),
        "lua_createtable": (None, state, integer, integer),
        "lua_pushlstring": (state, state, string, size),
        "lua_rawseti": (None, state, integer, C.c_longlong),
        "lua_setglobal": (None, state, string),
        "lua_checkstack": (integer, state, integer),
        "lua_tolstring": (state, state, integer, C.POINTER(size)),
        "luaL_loadbufferx": (integer, state, string, size, string, string),
        "lua_pushcclosure": (None, state, LuaFunction, integer),
        "lua_newuserdata": (C.POINTER(LuaStream), state, size),
        "luaL_testudata": (C.POINTER(LuaStream), state, integer, string),
        "luaL_setmetatable": (None, state, string),
        "luaL_fileresult": (integer, state, integer, string),
        "lua_pushnil": (None, state),
        "lua_pushvalue": (None, state, integer),
        "lua_settop": (None, state, integer),
        "lua_type": (integer, state, integer),
        "lua_pcallk": (integer, state, integer, integer, integer, C.c_ssize_t, state),
    }
    for name, (result, *args) in signatures.items():
        function = getattr(lua, name)
        function.restype, function.argtypes = result, args
    return lua


def run(argv):
    # As in lua.c, argv[0] denotes the interpreter when there is no script.
    i = 1
    chunks = []
    version = False
    while i < len(argv):
        option = argv[i]
        if option == "-v":
            version = True
        elif option == "-e" and i + 1 < len(argv):
            i += 1
            chunks.append(argv[i].encode())
        elif option == "--":
            i += 1
            break
        elif option.startswith("-"):
            raise ValueError("usage: lua_runner.py [-v] [-e code] [--] [script.lua [args...]]")
        else:
            break
        i += 1
    if not (version or chunks or i < len(argv)):
        raise ValueError("expected -v, -e code or a Lua script")

    lua = open_library()
    state = lua.luaL_newstate()
    if not state:
        raise RuntimeError("cannot create Lua state")

    def push(value):
        data = value.encode()
        lua.lua_pushlstring(state, data, len(data))

    def checked(status):
        if status:
            length = C.c_size_t()
            msg = lua.lua_tolstring(state, -1, C.byref(length))
            detail = C.string_at(msg, length.value).decode("utf-8", "replace") if msg else "Lua error"
            raise RuntimeError(detail)

    def execute(chunk, name):
        checked(lua.luaL_loadbufferx(state, chunk, len(chunk), name, None))
        checked(lua.lua_pcallk(state, 0, 0, 1, 0, None))

    try:
        lua.luaL_openlibs(state)
        # Report uncaught errors while their Lua frames are still live. This
        # handler is private to this interpreter process and survives changes
        # to the script's io, debug and os globals.
        # Keep both Lua C functions alive through Lua's finalizers in lua_close.
        file_callbacks = register_wide_open(lua, state)
        setup = br"""
            local exit, out, err, trace, describe = os.exit, io.stdout, io.stderr, debug.traceback, tostring
            local open, wide_open, native_loadfile, compile = io.open, _host_wide_open, loadfile, load
            _host_wide_open = nil
            function io.open(path, mode)
                mode = mode or "r"
                if type(path) == "string" and type(mode) == "string" and
                   (mode:match("^[rwa]%+?b*$") or mode:match("^[rwa]b+%+$")) then
                    if path:find("[\128-\255]") or mode:sub(-2) == "b+" then
                        -- Canonicalize update modes before passing them to the CRT.
                        local normalized = mode:sub(1, 1) .. (mode:find("+", 1, true) and "+" or "")
                                           .. (mode:find("b", 1, true) and "b" or "")
                        return wide_open(path, normalized)
                    end
                end
                return open(path, mode)
            end
            function loadfile(path, mode, ...)
                if type(path) ~= "string" then return native_loadfile(path, mode, ...) end
                local f, why = wide_open(path, "rb")
                if not f then return nil, why end
                local data, read_error = f:read("*a")
                f:close()
                if not data then return nil, read_error end
                if data:sub(1, 3) == "\239\187\191" then data = data:sub(4) end
                if data:sub(1, 1) == "#" then
                    data = data:sub((data:find("\n", 1, true) or #data) + 1)
                    if data:sub(1, 1) ~= "\27" then data = "\n" .. data end
                end
                return compile(data, "@" .. path, mode, ...)
            end
            local patched_loadfile = loadfile
            function dofile(path)
                local chunk, why = patched_loadfile(path)
                if not chunk then error(why, 2) end
                return chunk()
            end
            os.exit = function(...) out:flush(); err:flush(); return exit(...) end
            return function(message)
                err:write(trace(describe(message), 2), "\n")
                out:flush(); err:flush(); exit(1)
            end, loadfile
        """
        checked(lua.luaL_loadbufferx(state, setup, len(setup), b"=host", None))
        checked(lua.lua_pcallk(state, 0, 2, 0, 0, None))
        script = i if i < len(argv) else 0
        lua.lua_createtable(state, len(argv) - script - 1, script + 1)
        for index, value in enumerate(argv):
            push(value)
            lua.lua_rawseti(state, -2, index - script)
        lua.lua_setglobal(state, b"arg")
        if version:
            execute(b"print(_VERSION); io.stdout:flush()", b"=version")
        for chunk in chunks:
            execute(chunk, b"=(command line)")
        if script:
            # Use the same loader as the mock; keep it alive at stack index 2.
            lua.lua_pushvalue(state, 2)
            push(argv[script])
            checked(lua.lua_pcallk(state, 1, 2, 1, 0, None))
            if lua.lua_type(state, -2) == 0:  # nil, loader error
                checked(1)
            lua.lua_settop(state, -2)  # discard the padded second result
            args = argv[script + 1:]
            if not lua.lua_checkstack(state, len(args)):
                raise ValueError("too many Lua script arguments")
            for value in args:
                push(value)
            checked(lua.lua_pcallk(state, len(args), 0, 1, 0, None))
    finally:
        lua.lua_close(state)  # may finalize streams using file_callbacks
    return 0


if __name__ == "__main__":
    try:
        sys.exit(run(sys.argv))
    except (AttributeError, OSError, RuntimeError, ValueError) as exc:
        print(exc, file=sys.stderr)
        sys.exit(1)
