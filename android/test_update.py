"""On a running emulator: install version 1, then see it replace itself with the latest release.

python3 android/test_update.py quietly|button
"""

import re
import subprocess
import sys
import time

PKG = "com.smsledger.app"
APK = "android/app/build/outputs/apk/release/app-release.apk"


def adb(*args, check=True):
	return subprocess.run(["adb", *args], check=check, capture_output=True, text=True, timeout=120).stdout


def version():
	found = re.search(r"versionCode=(\d+)", adb("shell", "dumpsys", "package", PKG))
	return int(found.group(1)) if found else None


def log():
	tags = ("ModemUpdate:*", "PackageInstaller*:*", "AndroidRuntime:E", "ActivityTaskManager:*")
	return adb("logcat", "-d", *tags, "*:S")


def screenshot(name):
	with open(f"update-{name}.png", "wb") as f:
		subprocess.run(["adb", "exec-out", "screencap", "-p"], stdout=f, timeout=60)


def tap(*labels, swipe=False, tries=20):
	"""Tap the first thing on screen with one of these texts, scrolling down for it if asked."""
	width, height = map(int, re.findall(r"(\d+)x(\d+)", adb("shell", "wm", "size"))[-1])
	xml = ""
	for _ in range(tries):
		adb("shell", "uiautomator", "dump", "/sdcard/ui.xml", check=False)
		xml = adb("shell", "cat", "/sdcard/ui.xml", check=False)
		for label in labels:
			node = re.search(rf'text="{label}"[^>]*bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', xml, re.I)
			if node:
				x1, y1, x2, y2 = map(int, node.groups())
				adb("shell", "input", "tap", str((x1 + x2) // 2), str((y1 + y2) // 2))
				return
		if swipe:
			adb(
				"shell",
				"input",
				"swipe",
				*map(str, (width // 2, height * 7 // 10, width // 2, height * 3 // 10)),
			)
		time.sleep(1)
	screenshot("not-found")
	on_screen = [t for t in re.findall(r'text="([^"]+)"', xml) if t]
	print(log())
	sys.exit(f"Nothing on screen says {labels}, only {on_screen}")


how = sys.argv[1]
adb("install", "-g", APK)
adb("shell", "appops", "set", PKG, "REQUEST_INSTALL_PACKAGES", "allow")
assert version() == 1, version()
adb("shell", "am", "start", "-W", "-n", f"{PKG}/.MainActivity")
time.sleep(5)
screenshot("before")
if how == "button":
	tap("Check for updates", swipe=True)
	screenshot("checking")
	tap("Update", "Install")
for _ in range(60):
	if (version() or 0) > 1:
		break
	time.sleep(2)
screenshot("after")
print(log())
assert version() > 1, f"still version {version()}"
# the new version has to open too, not only be there


def opens(*start):
	"""Whether the app runs within half a minute of being started this way."""
	print(adb("shell", *start, check=False))
	for _ in range(15):
		if adb("shell", "pidof", PKG, check=False).strip():
			return True
		time.sleep(2)
	about = [
		x for x in adb("logcat", "-d").splitlines() if re.search(r"smsledger|FATAL|frozen|AndroidRuntime", x)
	]
	print("\n".join(about[-60:]))
	return False


from_icon = opens("monkey", "-p", PKG, "-c", "android.intent.category.LAUNCHER", "1")
if not from_icon:
	screenshot("not-open")
	print("by command instead:", opens("am", "start", "-n", f"{PKG}/.MainActivity"))
	sys.exit("the new version does not open")
time.sleep(5)
assert adb("shell", "pidof", PKG, check=False).strip(), "the new version does not stay open"
screenshot("opened")
print("updated itself to", version())
