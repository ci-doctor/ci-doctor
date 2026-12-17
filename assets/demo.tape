# Renders assets/demo.gif with VHS (https://github.com/charmbracelet/vhs): Claude Code with
# ci-doctor's MCP server explains a real failed numpy run (actions run 44946379365).
# Setup, in a numpy checkout at the failing commit (3cd8176):
#   ci-doctor agent install --target claude && ci-doctor --write-to .ci-doctor.yml matchers add official/python
#   export CI_DOCTOR_GITHUB_TOKEN=<read-only token>
# then: vhs path/to/assets/demo.tape   (writes demo.gif in the current directory)
Output demo.gif

Set Shell "bash"
Set FontSize 15
Set Width 1200
Set Height 900
Set Padding 20
Set Theme "Catppuccin Mocha"
Set TypingSpeed 40ms

Hide
Type "export PS1='~/numpy $ ' && alias claude='claude --strict-mcp-config --mcp-config .mcp.json' && clear"
Enter
Show

Type "claude"
Enter
Sleep 5s
Type "why did CI run 44946379365 fail?"
Sleep 500ms
Enter
Sleep 50s
