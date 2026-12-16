[app]
title = Grid Bot 2
package.name = gridbot2
package.domain = org.serzhan
source.dir = .
source.include_exts = py
version = 1.0
requirements = python3,kivy,openssl,certifi
orientation = portrait
fullscreen = 0
android.permissions = INTERNET
android.wakelock = True
android.archs = arm64-v8a, armeabi-v7a
android.accept_sdk_license = True
p4a.branch = v2024.01.21
android.api = 33
android.minapi = 24
android.ndk = 25b

[buildozer]
log_level = 2
warn_on_root = 0
