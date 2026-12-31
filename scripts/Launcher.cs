// Build with the Windows .NET Framework compiler; no installer or PATH changes.
using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Windows.Forms;
using System.Reflection;

[assembly: AssemblyTitle("RattlePlayer")]
[assembly: AssemblyProduct("RattlePlayer")]
[assembly: AssemblyVersion("0.12.0.0")]

static class Launcher {
    [STAThread]
    static int Main(string[] args) {
        bool test = args.Length == 1 && args[0] == "--self-test";
        try {
            string root = AppDomain.CurrentDomain.BaseDirectory;
            string runtime = Path.Combine(root, "runtime");
            string entry = Path.Combine(runtime, "app", "RattlePlayer.pyw");
            string exe = Path.Combine(runtime, test ? "python.exe" : "pythonw.exe");
            foreach (string file in new [] { exe, entry, Path.Combine(runtime, "python314._pth"),
                                            Path.Combine(runtime, "app", "core", "rattleplayer") }) {
                if (!File.Exists(file)) throw new FileNotFoundException("缺少运行文件，请完整解压便携包。", file);
            }
            var command = new StringBuilder("-I -B -S \"").Append(entry).Append('"');
            if (test) command.Append(" --self-test");
            else foreach (string path in args) {
                // Resolve relative filenames against the caller's original directory.
                string full = Path.GetFullPath(path);
                if (!File.Exists(full)) throw new FileNotFoundException("找不到指定的媒体文件。", full);
                command.Append(" \"").Append(full).Append('"');
            }
            var start = new ProcessStartInfo(exe, command.ToString()) {
                WorkingDirectory = runtime, UseShellExecute = false, CreateNoWindow = true,
                RedirectStandardOutput = test, RedirectStandardError = test
            };
            // Inherit the OS environment directly. Enumerating it through .NET
            // Framework fails if a parent supplied e.g. both NO_PROXY and no_proxy.
            // The bundled ._pth plus -I/-S isolate Python; Tk is isolated at entry.
            using (var process = Process.Start(start)) {
                if (test) {
                    process.OutputDataReceived += (sender, e) => { if (e.Data != null) Console.WriteLine(e.Data); };
                    process.ErrorDataReceived += (sender, e) => { if (e.Data != null) Console.Error.WriteLine(e.Data); };
                    process.BeginOutputReadLine();
                    process.BeginErrorReadLine();
                }
                process.WaitForExit();
                return process.ExitCode;
            }
        } catch (Exception ex) {
            if (test) Console.Error.WriteLine(ex.Message);
            else MessageBox.Show(ex.Message, "RattlePlayer", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
