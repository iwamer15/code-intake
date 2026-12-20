using System;
using System.IO;

namespace ReportTool
{
    /// <summary>結果のCSVを読み、不合格の件数を表示する</summary>
    public class Program
    {
        public static void Main(string[] args)
        {
            var summary = new Summary();
            foreach (var line in File.ReadAllLines("report.csv"))
            {
                summary.Add(line);
            }
            Console.WriteLine($"NG: {summary.NgCount}");
        }
    }

    public class Summary
    {
        public int NgCount { get; private set; }

        /// <summary>1行を数える</summary>
        public void Add(string line)
        {
            if (line.EndsWith("NG"))
            {
                NgCount++;
            }
        }
    }
}
