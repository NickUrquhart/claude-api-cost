class ClaudeUsageTracker < Formula
  desc "Claude usage per billing cycle at API list prices, with a live HTML report"
  homepage "https://github.com/NickUrquhart/Claude-Usage-Tracker"
  # Private repository: fetched over SSH with your own GitHub key; no token is stored.
  url "git@github.com:NickUrquhart/Claude-Usage-Tracker.git",
      using:    :git,
      tag:      "v0.2.0",
      revision: "5475a5d1cfa4f75b79d03571e78b863d16404827"
  head "git@github.com:NickUrquhart/Claude-Usage-Tracker.git", using: :git, branch: "main"

  depends_on "python@3.15"

  def python3
    formula_opt_bin("python@3.15")/"python3.15"
  end

  def install
    libexec.install "claude_usage_tracker"
    (libexec/"run.py").write <<~PYTHON
      import os, sys
      sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
      from claude_usage_tracker.cli import main
      raise SystemExit(main())
    PYTHON
    # Compile now so running it never writes into the installed files.
    system python3, "-I", "-m", "compileall", "-q", libexec
    # -I: ignore PYTHONPATH, user site-packages and the current folder.
    (bin/"claude-usage").write <<~SH
      #!/bin/sh
      exec "#{python3}" -I "#{libexec}/run.py" "$@"
    SH
  end

  def caveats
    <<~EOS
      Keep the live report updated in the background, then open it:
        brew services start claude-usage-tracker
        claude-usage open

      Settings, usage data and the report are kept in one folder:
        ~/Library/Application Support/claude-usage-tracker

      To remove everything:
        brew services stop claude-usage-tracker
        claude-usage delete-data
        brew uninstall claude-usage-tracker
        brew untap nickurquhart/claude-usage-tracker
    EOS
  end

  service do
    run [opt_bin/"claude-usage", "refresh"]
    run_type :interval
    interval 60
    process_type :background
  end

  test do
    assert_match version.to_s, shell_output("#{bin}/claude-usage --version")
    assert_match "claude-opus-5-5", shell_output("#{bin}/claude-usage --data-dir #{testpath}/data prices")
    assert_match "No usage recorded", shell_output("#{bin}/claude-usage --data-dir #{testpath}/data report")
  end
end
