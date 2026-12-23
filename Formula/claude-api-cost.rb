class ClaudeApiCost < Formula
  desc "What your Claude usage would cost at API list prices, with a live report"
  homepage "https://github.com/NickUrquhart/claude-api-cost"
  license "MIT"
  # Public repository: fetched over HTTPS, no sign-in. The revision pins the exact commit the tag
  # must point to (the updater and packaging/check-release.py both check it is on main).
  url "https://github.com/NickUrquhart/claude-api-cost.git",
      using:    :git,
      tag:      "v0.9.0",
      revision: "9852b08829b9eefbdcc5c837cc137e08568623f6"
  head "https://github.com/NickUrquhart/claude-api-cost.git", using: :git, branch: "main"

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

    # The menu bar app: App Sandbox, no network entitlement, read-only access to the data folder's status subfolder.
    app = libexec/"Claude API Cost.app"
    (app/"Contents/MacOS").mkpath
    system "swiftc", "-O", "-target", "#{Hardware::CPU.arch}-apple-macos13.0",
           "-o", app/"Contents/MacOS/claude-api-cost-menubar", "menubar/main.swift"
    (app/"Contents/Info.plist").write File.read("menubar/Info.plist").gsub("VERSION", version.to_s)
    # What "Open Report" starts, because the sandboxed app can't open the report itself (releases after 0.9.0).
    if File.directory?("menubar/open-report")
      helper = app/"Contents/Helpers/Open Report.app/Contents"
      (helper/"MacOS").install "menubar/open-report/open-report"
      chmod 0755, helper/"MacOS/open-report"
      (helper/"Info.plist").write File.read("menubar/open-report/Info.plist").gsub("VERSION", version.to_s)
      system "codesign", "--force", "--sign", "-", helper.parent
    end
    system "codesign", "--force", "--sign", "-", "--options", "runtime",
           "--entitlements", "menubar/entitlements.plist", app
  end

  def caveats
    <<~EOS
      Start it: keeps the live report updated, shows your usage limits and this
      cycle's cost in the menu bar, and sets Claude Code's status line (where the
      limits come from):
        claude-api-cost start
        claude-api-cost open        # the live report

      Settings, usage data and the report are kept in one folder:
        ~/Library/Application Support/claude-api-cost

      To remove everything (jobs, menu bar app, data, program and tap) in one go:
        claude-api-cost uninstall
      After a plain `brew uninstall`, the background jobs clean up after themselves
      within about 10 minutes (Homebrew's cache, trust entry and tap stay).
    EOS
  end

  test do
    assert_match version.to_s, shell_output("#{bin}/claude-api-cost --version")
    assert_match "claude-opus-5-5", shell_output("#{bin}/claude-api-cost --data-dir #{testpath}/data prices")
    assert_match "No usage recorded", shell_output("#{bin}/claude-api-cost --data-dir #{testpath}/data report")
    if OS.mac?
      app = libexec/"Claude API Cost.app"
      # The signed entitlements, exactly (values included): App Sandbox on and nothing else granted
      # but read-only access to the status subfolder of the data folder (no network, no wider path, nothing added later).
      require "json"
      plist = shell_output("codesign -d --entitlements - --xml '#{app}' 2>/dev/null | plutil -convert json -o - -")
      assert_equal({ "com.apple.security.app-sandbox"                                            => true,
                     "com.apple.security.temporary-exception.files.home-relative-path.read-only" =>
                       ["/Library/Application Support/claude-api-cost/status/"] },
                   JSON.parse(plist))
    end
  end
end
