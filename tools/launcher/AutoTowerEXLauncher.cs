using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Text;
using System.Windows.Forms;

[assembly: AssemblyTitle("AutoTowerEX Studio")]
[assembly: AssemblyDescription("AutoTowerEX Studio Native Windows Launcher")]
[assembly: AssemblyProduct("AutoTowerEX Studio")]
[assembly: AssemblyVersion("2.0.0.0")]
[assembly: AssemblyFileVersion("2.0.0.0")]

namespace AutoTowerEXLauncher
{
    internal static class Program
    {
        private const string AppTitle = "AutoTowerEX Studio";

        [STAThread]
        private static int Main(string[] args)
        {
            try
            {
                string exePath = Assembly.GetExecutingAssembly().Location;
                string appDir = Path.GetDirectoryName(exePath);
                if (string.IsNullOrEmpty(appDir))
                {
                    appDir = AppDomain.CurrentDomain.BaseDirectory;
                }
                appDir = Path.GetFullPath(appDir).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);

                string appPy = Path.Combine(appDir, "app.py");
                if (!File.Exists(appPy))
                {
                    ShowError(
                        "未在当前目录找到主程序文件 (app.py)。\n\n" +
                        "请确认已将完整压缩包解压到同一文件夹后再运行，\n" +
                        "不要只单独复制 AutoTowerEX.exe。\n\n" +
                        "当前目录：" + appDir
                    );
                    return 2;
                }

                string pythonExe;
                bool useIsolated;
                bool hideWindow;
                if (!TryFindPython(appDir, out pythonExe, out useIsolated, out hideWindow))
                {
                    ShowError(
                        "未找到内置 Python 运行环境 (python\\pythonw.exe) 或开发虚拟环境 (.venv)。\n\n" +
                        "请确认您下载的是完整绿色便携包 (AutoTowerEX-win-x64-*.zip)\n" +
                        "并已完整解压，或先在源码目录配置好 .venv 环境。\n\n" +
                        "当前目录：" + appDir
                    );
                    return 3;
                }

                bool waitForExit = false;
                var forwardedArgs = new List<string>();
                if (args != null)
                {
                    for (int i = 0; i < args.Length; i++)
                    {
                        string arg = args[i];
                        if (string.Equals(arg, "--wait", StringComparison.OrdinalIgnoreCase))
                        {
                            waitForExit = true;
                            continue;
                        }
                        if (string.Equals(arg, "--screenshot-dir", StringComparison.OrdinalIgnoreCase) ||
                            arg.StartsWith("--screenshot-dir=", StringComparison.OrdinalIgnoreCase) ||
                            string.Equals(arg, "--help", StringComparison.OrdinalIgnoreCase) ||
                            string.Equals(arg, "-h", StringComparison.OrdinalIgnoreCase))
                        {
                            waitForExit = true;
                        }
                        forwardedArgs.Add(arg);
                    }
                }

                var argList = new List<string>();
                if (useIsolated)
                {
                    argList.Add("-I");
                }
                argList.Add("-X");
                argList.Add("utf8");
                argList.Add(appPy);
                argList.AddRange(forwardedArgs);

                var psi = new ProcessStartInfo
                {
                    FileName = pythonExe,
                    Arguments = BuildArgumentString(argList),
                    WorkingDirectory = appDir,
                    UseShellExecute = false,
                    CreateNoWindow = hideWindow,
                    WindowStyle = hideWindow ? ProcessWindowStyle.Hidden : ProcessWindowStyle.Normal
                };

                psi.EnvironmentVariables["PYTHONUTF8"] = "1";
                if (useIsolated)
                {
                    psi.EnvironmentVariables.Remove("PYTHONHOME");
                    psi.EnvironmentVariables.Remove("PYTHONPATH");
                    string pyDir = Path.GetDirectoryName(pythonExe) ?? "";
                    string oldPath = psi.EnvironmentVariables["PATH"] ?? "";
                    if (!string.IsNullOrEmpty(pyDir))
                    {
                        psi.EnvironmentVariables["PATH"] = pyDir + Path.PathSeparator + oldPath;
                    }
                }
                else
                {
                    string existingPp = psi.EnvironmentVariables["PYTHONPATH"] ?? "";
                    if (string.IsNullOrEmpty(existingPp))
                    {
                        psi.EnvironmentVariables["PYTHONPATH"] = appDir;
                    }
                    else if (!ContainsPathEntry(existingPp, appDir))
                    {
                        psi.EnvironmentVariables["PYTHONPATH"] = appDir + Path.PathSeparator + existingPp;
                    }
                }

                using (Process proc = Process.Start(psi))
                {
                    if (proc == null)
                    {
                        ShowError("无法启动 Python 进程：" + pythonExe);
                        return 4;
                    }

                    if (waitForExit)
                    {
                        proc.WaitForExit();
                        return proc.ExitCode;
                    }

                    // Brief guard window: catch immediate OS/DLL loader failure (e.g., 0xC0000135)
                    // without blocking normal GUI startup.
                    if (proc.WaitForExit(1200) && proc.ExitCode != 0)
                    {
                        string crashLog = Path.Combine(appDir, "logs", "startup_crash.log");
                        string hexCode = "0x" + proc.ExitCode.ToString("X8");
                        string extra = File.Exists(crashLog)
                            ? "\n详细错误日志已保存到：\n" + crashLog
                            : "\n可能是系统缺少 VC++ 运行库，或安全软件拦截了 python 目录下的 DLL 文件。";
                        ShowError(
                            "AutoTowerEX Studio 启动异常退出（退出码：" + proc.ExitCode + " / " + hexCode + "）。" + extra
                        );
                        return proc.ExitCode;
                    }
                }

                return 0;
            }
            catch (Exception ex)
            {
                ShowError("启动 AutoTowerEX Studio 时发生异常：\n\n" + ex.Message);
                return 1;
            }
        }

        private static bool TryFindPython(
            string appDir,
            out string pythonExe,
            out bool useIsolated,
            out bool hideWindow)
        {
            string portablePythonw = Path.Combine(appDir, "python", "pythonw.exe");
            if (File.Exists(portablePythonw))
            {
                pythonExe = portablePythonw;
                useIsolated = true;
                hideWindow = false;
                return true;
            }

            string venvPythonw = Path.Combine(appDir, ".venv", "Scripts", "pythonw.exe");
            if (File.Exists(venvPythonw))
            {
                pythonExe = venvPythonw;
                useIsolated = false;
                hideWindow = false;
                return true;
            }

            string portablePython = Path.Combine(appDir, "python", "python.exe");
            if (File.Exists(portablePython))
            {
                pythonExe = portablePython;
                useIsolated = true;
                hideWindow = true;
                return true;
            }

            string venvPython = Path.Combine(appDir, ".venv", "Scripts", "python.exe");
            if (File.Exists(venvPython))
            {
                pythonExe = venvPython;
                useIsolated = false;
                hideWindow = true;
                return true;
            }

            pythonExe = null;
            useIsolated = false;
            hideWindow = false;
            return false;
        }

        private static bool ContainsPathEntry(string pathList, string target)
        {
            string[] parts = pathList.Split(new[] { Path.PathSeparator }, StringSplitOptions.RemoveEmptyEntries);
            for (int i = 0; i < parts.Length; i++)
            {
                if (string.Equals(parts[i].Trim(), target, StringComparison.OrdinalIgnoreCase))
                {
                    return true;
                }
            }
            return false;
        }

        private static string BuildArgumentString(List<string> args)
        {
            var sb = new StringBuilder();
            for (int i = 0; i < args.Count; i++)
            {
                if (i > 0)
                {
                    sb.Append(' ');
                }
                sb.Append(QuoteArg(args[i]));
            }
            return sb.ToString();
        }

        private static string QuoteArg(string arg)
        {
            if (arg == null)
            {
                return "\"\"";
            }
            if (arg.Length == 0)
            {
                return "\"\"";
            }

            bool needsQuotes = false;
            for (int i = 0; i < arg.Length; i++)
            {
                char c = arg[i];
                if (char.IsWhiteSpace(c) || c == '"')
                {
                    needsQuotes = true;
                    break;
                }
            }
            if (!needsQuotes)
            {
                return arg;
            }

            var sb = new StringBuilder();
            sb.Append('"');
            int backslashes = 0;
            for (int i = 0; i < arg.Length; i++)
            {
                char c = arg[i];
                if (c == '\\')
                {
                    backslashes++;
                }
                else if (c == '"')
                {
                    sb.Append('\\', backslashes * 2 + 1);
                    sb.Append('"');
                    backslashes = 0;
                }
                else
                {
                    if (backslashes > 0)
                    {
                        sb.Append('\\', backslashes);
                        backslashes = 0;
                    }
                    sb.Append(c);
                }
            }
            if (backslashes > 0)
            {
                sb.Append('\\', backslashes * 2);
            }
            sb.Append('"');
            return sb.ToString();
        }

        private static void ShowError(string message)
        {
            try
            {
                MessageBox.Show(message, AppTitle, MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
            catch
            {
                // Best-effort UI error display.
            }
        }
    }
}
