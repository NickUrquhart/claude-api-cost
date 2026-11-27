class ClaudeApiCost < Formula
  desc "What your Claude usage would cost at API list prices, with a live report"
  homepage "https://github.com/NickUrquhart/claude-api-cost"
  # Private repository: fetched over SSH with your own GitHub key; no token is stored.
  url "git@github.com:NickUrquhart/claude-api-cost.git",
      using:    :git,
      tag:      "v0.3.0",
      revision: "c20589a8a7ad28d73de642d83fe80b0f8f390b80"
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
  end

  def caveats
    <<~EOS
      Keep the live report updated in the background, then open it:
        brew services start claude-api-cost
        claude-api-cost open

      Settings, usage data and the report are kept in one folder:
        ~/Library/Application Support/claude-api-cost

      To remove everything:
        brew services stop claude-api-cost
        claude-api-cost delete-data
        brew uninstall claude-api-cost
        brew untap nickurquhart/claude-api-cost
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
  end
end
