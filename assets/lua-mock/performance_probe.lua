-- Pure Lua recorder. Inject a verified seconds clock and provenance; no native API guessed.
-- Export returns a table; serialize outside the measured interval with your actual encoder.
local M = {}
function M.new(clock, metadata)
  assert(type(clock) == 'function' and type(metadata) == 'table')
  local start = clock()
  assert(type(start) == 'number' and start == start and math.abs(start) < math.huge)
  local p = {milestones = {}, frames = {}, cursor = 1, resources = {}, dropped_snapshots = 0}
  local last = start
  function p:mark(name)
    assert(name == 'first_visible' or name == 'home_interactive' or name == 'resources_ready' or name == 'level_playable')
    local now = clock()
    assert(type(now) == 'number' and now >= last and now < math.huge)
    last = now
    if self.milestones[name] == nil then self.milestones[name] = (now - start) * 1000 end
  end
  function p:frame_ms(value)
    assert(type(value) == 'number' and value >= 0 and value < math.huge)
    self.frames[self.cursor] = value
    self.cursor = self.cursor % 600 + 1
  end
  function p:snapshot(stage, controls, listeners, audio)
    assert(type(stage) == 'string' and #stage > 0)
    for _, v in ipairs({controls, listeners, audio}) do
      assert(type(v) == 'number' and v >= 0 and v < math.huge and v % 1 == 0)
    end
    assert(controls ~= nil and listeners ~= nil and audio ~= nil)
    if #self.resources >= 128 then self.dropped_snapshots = self.dropped_snapshots + 1; return end
    self.resources[#self.resources + 1] = {stage = stage, controls = controls, listeners = listeners, audio_instances = audio}
  end
  function p:export()
    local out = {}
    for k, v in pairs(metadata) do out[k] = v end
    out.milestones_ms, out.frames_ms, out.resources = {}, {}, {}
    for k, v in pairs(self.milestones) do out.milestones_ms[k] = v end
    for i = 1, #self.frames do out.frames_ms[i] = self.frames[i] end
    for i, row in ipairs(self.resources) do
      out.resources[i] = {stage = row.stage, controls = row.controls, listeners = row.listeners, audio_instances = row.audio_instances}
    end
    out.dropped_snapshots = self.dropped_snapshots
    out.frame_window = 'last_600_samples_ring_unordered'
    return out
  end
  return p
end
return M
