# Run inside a DeepSeek Harness PowerShell tool, without changing the live profile.
# This tests discovery for this repository, not the active chat's catalog.
$ErrorActionPreference = 'Stop'
if (-not $env:DSH_NODE_EXECUTABLE -or -not $env:DSH_INSTALL_DIR) {
    throw 'Run this check from a DeepSeek Harness PowerShell tool (DSH_NODE_EXECUTABLE and DSH_INSTALL_DIR required).'
}
$code = @'
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { realpathSync } = require('node:fs');
const assert = require('node:assert/strict');
(async () => {
  const dir = path.resolve(process.env.DSH_INSTALL_DIR, '../dsh-skill-filesystem/lib/index.js');
  const { FileSystemSkillProvider } = await import(pathToFileURL(dir));
  const cwd = process.cwd();
  // Use Node file I/O and keep home skills, watchers and the actual session out of the test.
  const provider = new FileSystemSkillProvider(
    { get() {}, inject() {}, logger: { warn: console.warn } },
    { signal: new AbortController().signal, invalidate() {} },
    { watch: false, agentsHome: path.join(cwd,'.agents/none'), dshHome: path.join(cwd,'.dsh/none') });
  try {
    for (const root of [cwd, path.join(cwd, 'src')]) {
      const opts = { cwd: root };
      const list = await provider.list(opts);
      assert.notEqual(list.complete, false, 'Incomplete discovery');
      const entries = list.candidates ?? list;
      for (const name of ['rattle', 'antt']) {
        const matches = entries.filter(x => x.name === name && x.source.startsWith('project-'));
        assert.equal(matches.length, 1, `${name}: absent or shadowed by another project skill`);
        const item = matches[0];
        assert.equal(item.source, 'project-agents');
        const skill = await provider.get(item, opts);
        assert.equal(skill?.name, name);
        assert.equal(realpathSync(skill.path), realpathSync(path.join(cwd,'.agents','skills',name,'SKILL.md')));
        assert.ok(skill.content.trim(), `${name}: missing instructions`);
        assert.ok(skill.invocation.modelInvocable && skill.invocation.userInvocable, `${name}: invocation disabled`);
        console.log(`${root}: ${name} loaded (${skill.content.length} chars, model + user)`);
      }
    }
  } finally { await provider.dispose(); }
})().catch(e => { console.error(e.message); process.exitCode = 1; });
'@
$start = [System.Diagnostics.ProcessStartInfo]::new($env:DSH_NODE_EXECUTABLE)
$start.WorkingDirectory = Split-Path -Parent $PSScriptRoot
$start.Environment['ELECTRON_RUN_AS_NODE'] = '1'
$start.UseShellExecute = $false
$start.RedirectStandardOutput = $true
$start.RedirectStandardError = $true
$start.ArgumentList.Add('-e')
$start.ArgumentList.Add($code)
$proc = [Diagnostics.Process]::Start($start)
try {
    $out = $proc.StandardOutput.ReadToEndAsync()
    $err = $proc.StandardError.ReadToEndAsync()
    if (-not $proc.WaitForExit(30000)) {
        $proc.Kill()
        throw 'Skill discovery timed out.'
    }
    if ($out.Result) { Write-Output $out.Result.TrimEnd() }
    if ($proc.ExitCode -ne 0) { throw "DSH skill check failed: $($err.Result)" }
    if ($err.Result) { Write-Warning $err.Result.TrimEnd() }
} finally { $proc.Dispose() }
