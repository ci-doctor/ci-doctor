# Renders assets/demo.gif with VHS (https://github.com/charmbracelet/vhs):
#   cd <dir with failing-job.log and a .ci-doctor.yml selecting official/python> && vhs /path/to/assets/demo.tape
# failing-job.log: a failed numpy CI job (actions run 44946379365), 7 MB / 50k lines.
Output assets/demo.gif

Set Shell "bash"
Set FontSize 15
Set Width 1200
Set Height 900
Set Padding 20
Set Theme "Catppuccin Mocha"
Set TypingSpeed 45ms

Hide
Type "export PS1='$ ' FORCE_COLOR=1 COLUMNS=110 && clear"
Enter
Show

Type "# a failed numpy CI job: 7 MB of log, one real failure somewhere inside"
Sleep 500ms
Enter
Type "du -h failing-job.log && wc -l < failing-job.log"
Enter
Sleep 2s

Type "ci-doctor analyze failing-job.log | head -30"
Sleep 500ms
Enter
Sleep 9s
