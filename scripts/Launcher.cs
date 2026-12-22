// Raw streams preserve UTF-8 framing even when a GUI client has no console.
using System;
using System.IO;
using System.Diagnostics;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading.Tasks;

internal static class Launcher {
    static string Quote(string arg) {
        var b = new StringBuilder("\"");
        int slashes = 0;
        foreach (char c in arg) {
            if (c == '\\') { slashes++; continue; }
            b.Append('\\', c == '"' ? 2 * slashes + 1 : slashes).Append(c);
            slashes = 0;
        }
        return b.Append('\\', 2 * slashes).Append('"').ToString();
    }
    static Task Pipe(Stream source, Stream destination, bool close) {
        return Task.Run(() => {
            try {
                var buffer = new byte[32768];
                int n;
                while ((n = source.Read(buffer, 0, buffer.Length)) != 0) {
                    destination.Write(buffer, 0, n);
                    destination.Flush();
                }
            } catch (IOException) {
                // Client disconnected or child exited.
            } finally {
                if (close) destination.Dispose();
            }
        });
    }
    static int Main(string[] args) {
        try {
            string home = Directory.GetParent(AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\')).FullName;
            string id = File.ReadAllText(Path.Combine(home, "active")).Trim();
            if (!Regex.IsMatch(id, @"^\d+\.\d+\.\d+-[0-9a-f]{16}$"))
                throw new InvalidDataException("Invalid FineReport MCP release");
            string dir = Path.Combine(home, "versions", id);
            string exe = Path.Combine(dir, "ServiceHost.exe");
            if (!File.Exists(exe)) exe = Path.Combine(dir, "FineReport-MCP.exe");
            var start = new ProcessStartInfo(exe, args.Length == 0 ? "serve" : String.Join(" ", Array.ConvertAll(args, Quote)));
            start.UseShellExecute = false;
            start.CreateNoWindow = true;
            start.RedirectStandardInput = true;
            start.RedirectStandardOutput = true;
            start.RedirectStandardError = true;
            start.EnvironmentVariables["FR_MCP_HOME"] = home;
            start.EnvironmentVariables["PYINSTALLER_RESET_ENVIRONMENT"] = "1";
            using (var child = Process.Start(start)) {
                Pipe(Console.OpenStandardInput(), child.StandardInput.BaseStream, true);
                var output = Pipe(child.StandardOutput.BaseStream, Console.OpenStandardOutput(), false);
                var errors = Pipe(child.StandardError.BaseStream, Console.OpenStandardError(), false);
                child.WaitForExit();
                Task.WaitAll(output, errors);
                return child.ExitCode;
            }
        } catch (Exception ex) {
            Console.Error.WriteLine("FineReport MCP failed to launch: " + ex.Message);
            return 1;
        }
    }
}
