# Xcode DerivedData on a disposable APFS image

This prototype caps one build output path. Use a small local fixture and leave the regular project and global Xcode settings in place.

1. Create a sparse APFS image with `hdiutil create -size 2g -fs APFS -volname QuotaProbe -type SPARSE ./quota-probe`.
2. Attach it with `hdiutil attach -nomount ./quota-probe.sparseimage`. Use `diskutil apfs list` to identify the image's synthesized container from its physical store. Confirm that the store belongs to the attached image.
3. Run `diskutil apfs addVolume <image-container> APFS QuotaProbeBuilds -quota 96m`. Verify the quota with `diskutil apfs list <image-container>` and verify that `diskutil info /Volumes/QuotaProbeBuilds` reports Disk Image.
4. Run `xcodebuild -project Probe.xcodeproj -scheme Probe -derivedDataPath /Volumes/QuotaProbeBuilds/DD build`. Confirm the volume is mounted before each invocation so a missing mount cannot send writes to the host filesystem. Leave other Xcode settings at their defaults for this experiment.
5. For an exhaustion test, write a bounded filler file on the verified image volume and start a build into a fresh DerivedData directory there. Remove the filler before retrying. After all builds stop, detach the image's device with `hdiutil detach <image-device>`. Return to the original behavior by dropping the `-derivedDataPath` option. The detached image can be kept or deleted.

The test on macOS returned ENOSPC on the image and Xcode reported BUILD FAILED during ClangStatCache. The same build succeeded after removing the filler. Products, intermediates, and SDK stat caches were under the quota. A sampled `lsof` capture showed the Xcode process holding the SwiftPM package collection SQLite database, WAL and SHM for writing on the system volume. Brief opens and writes by helper processes were outside the scope of this capture.

System temporary files, shared package caches, custom script output, simulator data, logs, and swap can still consume system space. The sparse image backing file also grows on the host volume. Use a separate physical store for a stronger storage boundary. Attaching this prototype makes no changes to the host APFS container.
