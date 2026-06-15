Feature: Doctor env report and disk-space preflight
  `hoopclips doctor` is a read-only environment check: ffmpeg/ffprobe presence + versions,
  free disk space. It exits 0 when everything is fine and 2 with one actionable line per
  failing check. The same module's check_free_space() pre-empts write-heavy stages when
  the disk is nearly full — the user sees a clear refusal, not a cryptic ffmpeg crash.

  Scenario: Doctor reports a healthy environment
    When I run doctor
    Then the doctor command succeeds
    And the output mentions "ffmpeg"
    And the output mentions "ffprobe"
    And the output mentions "disk"
    And the output mentions "ready"

  Scenario: Doctor reports optional detectors as a non-fatal section
    Given no GEMINI_API_KEY in the environment
    When I run doctor
    Then the output mentions "optional"
    And the output mentions "gemini-key"
    And the output mentions "GEMINI_API_KEY not set"

  Scenario: Doctor explains how to install a missing ffmpeg
    Given ffmpeg is not available
    When I run doctor
    Then the doctor command fails with exit code 2
    And the output mentions "install"
    And the output mentions "ffmpeg"

  Scenario: Doctor flags a nearly-full disk
    Given only 100 MB of disk space is free
    When I run doctor
    Then the doctor command fails with exit code 2
    And the output mentions "free up"

  Scenario: Cutting refuses to start on a nearly-full disk
    Given a placeholder video file
    And a candidates file with 1 event already in the workdir
    And only 100 MB of disk space is free
    When I run cut with default padding
    Then the cut command fails with exit code 2
    And the error output mentions "disk space"

  Scenario: Merging parts refuses to start on a nearly-full disk
    Given the burst game video split into 2 sequential parts
    And only 100 MB of disk space is free
    When I run detect on all parts
    Then the detect command fails with exit code 2
    And the error output mentions "disk space"
