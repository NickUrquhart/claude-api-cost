class ClaudeApiCost < Formula
  desc "What your Claude usage would cost at API list prices, with a live report"
  homepage "https://github.com/NickUrquhart/claude-api-cost"
  # Private repository: fetched over SSH with your own GitHub key; no token is stored.
  url "git@github.com:NickUrquhart/claude-api-cost.git",
      using:    :git,
      tag:      "v0.4.0",
      revision: "77997e50168a39290c08068daf7e43a508ecf7ca"
  head "git@github.com:NickUrquhart/claude-api-cost.git", using: :git, branch: "main"

  depends_on "python@3.15"

  def python3
    formula_opt_bin("python@3.15")/"python3.15"
  end

  def install
    libexec.install "claude_api_cost"
    (libexec/"run.py").write <<~PYTHON
      import os, sys
      sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
      from claude_api_cost.cli import main
      raise SystemExit(main())
    PYTHON
    # Compile now so running it never writes into the installed files.
    system python3, "-I", "-m", "compileall", "-q", libexec
    # -I: ignore PYTHONPATH, user site-packages and the current folder.
    (bin/"claude-api-cost").write <<~SH
      #!/bin/sh
      exec "#{python3}" -I "#{libexec}/run.py" "$@"
    SH
    return unless OS.mac?

    # The menu bar app: App Sandbox, no network entitlement, read-only access to the data folder.
    app = libexec/"Claude API Cost.app"
    (app/"Contents/MacOS").mkpath
    system "swiftc", "-O", "-target", "#{Hardware::CPU.arch}-apple-macos13.0",
           "-o", app/"Contents/MacOS/claude-api-cost-menubar", "menubar/main.swift"
    (app/"Contents/Info.plist").write File.read("menubar/Info.plist").gsub("VERSION", version.to_s)
    system "codesign", "--force", "--sign", "-", "--options", "runtime",
           "--entitlements", "menubar/entitlements.plist", app
  end

  def caveats
    <<~EOS
      Keep the live report updated in the background, then open it:
        brew services start claude-api-cost
        claude-api-cost open

      Show your plan's usage limits and this cycle's cost in the menu bar:
        claude-api-cost menubar on
      (This also sets Claude Code's status line, which is where the limits come from.)

      Settings, usage data and the report are kept in one folder:
        ~/Library/Application Support/claude-api-cost

      To remove everything (service, menu bar app, data, program and tap) in one go:
        claude-api-cost uninstall
      `brew uninstall` on its own leaves the background job and your data behind.
    EOS
  end

  service do
    run [opt_bin/"claude-api-cost", "refresh"]
    run_type :interval
    interval 60
    process_type :background
  end

  test do
    assert_match version.to_s, shell_output("#{bin}/claude-api-cost --version")
    assert_match "claude-opus-5-5", shell_output("#{bin}/claude-api-cost --data-dir #{testpath}/data prices")
    assert_match "No usage recorded", shell_output("#{bin}/claude-api-cost --data-dir #{testpath}/data report")
    if OS.mac?
      app = libexec/"Claude API Cost.app"
      entitlements = shell_output("codesign -d --entitlements - '#{app}' 2>/dev/null")
      assert_match "com.apple.security.app-sandbox", entitlements
      refute_match "network", entitlements
    end
  end
end
