using System.Collections.Generic;
using System.IO;
using System.Linq;
using System;
using Gauntlet;
using UnrealGame;

namespace LyraGame.Automation
{
	public class AutomationPlatformPerformanceTest : DefaultTest
	{
		private const string ControllerName = "AutomationPlatformGauntletController";

		public AutomationPlatformPerformanceTest(UnrealTestContext inContext)
			: base(inContext)
		{
		}

		public override UnrealTestConfig GetConfiguration()
		{
			UnrealTestConfig config = base.GetConfiguration();
			UnrealTestRole clientRole = config.RequireRole(UnrealTargetRole.Client);
			clientRole.Controllers.Add(ControllerName);

			string profileSecondsText = Globals.Params.ParseValue("ProfileSeconds", "15");
			int profileSeconds = 15;
			Int32.TryParse(profileSecondsText, out profileSeconds);
			profileSeconds = Math.Max(1, profileSeconds);
			clientRole.CommandLine += $" -AutomationPlatformProfileSeconds={profileSeconds}";
			clientRole.CommandLine += " -csvCategories=Frame,FrameTime,CPU,GPU,Memory";

			config.MaxDuration = profileSeconds + 180;
			config.MaxDurationReachedResult = EMaxDurationReachedResult.Failure;
			return config;
		}

		public override void SaveArtifacts_DEPRECATED(string outputPath)
		{
			base.SaveArtifacts_DEPRECATED(outputPath);

			string uploadDir = Globals.Params.ParseValue("uploaddir", "");
			if (string.IsNullOrWhiteSpace(uploadDir) || TestInstance?.ClientApps == null || TestInstance.ClientApps.Count == 0)
			{
				return;
			}

			string csvDir = Path.Combine(TestInstance.ClientApps[0].ArtifactPath, "Profiling", "CSV");
			if (!Directory.Exists(csvDir))
			{
				return;
			}

			string targetDir = Path.Combine(uploadDir, "CSV");
			Directory.CreateDirectory(targetDir);
			foreach (string csvFile in Directory.GetFiles(csvDir, "*.csv"))
			{
				File.Copy(csvFile, Path.Combine(targetDir, Path.GetFileName(csvFile)), true);
			}
		}
	}
}
