-- osascript press-connect.applescript <device name> <timeout s>
--
-- Press Connect on macOS's Bluetooth "Connection Request from: <device name>" dialog (BluetoothUIServer), and on
-- nothing else: the window title must match exactly. pair-assist.py --auto runs it while bleak connects, which is
-- what raises the dialog. Prints what it did; "timeout: ..." if no such dialog appeared.
--
-- Needs Accessibility for the program that runs it: System Settings > Privacy & Security > Accessibility, for the
-- terminal or editor by hand, or /usr/bin/osascript for a launchd agent.
on run argv
	set want to "Connection Request from: " & (item 1 of argv)
	set timeoutS to (item 2 of argv) as integer
	set procs to {"BluetoothUIServer", "UserNotificationCenter"}
	set t0 to current date
	tell application "System Events"
		repeat while ((current date) - t0) < timeoutS
			repeat with pn in procs
				if exists process pn then
					repeat with w in (windows of process pn)
						set wTitle to ""
						try
							set wTitle to (name of w) as text
						end try
						if wTitle is want then
							click button "Connect" of w
							return "clicked Connect: " & wTitle & " (" & pn & ")"
						end if
					end repeat
				end if
			end repeat
			delay 0.5
		end repeat
	end tell
	return "timeout: no dialog titled " & want
end run
