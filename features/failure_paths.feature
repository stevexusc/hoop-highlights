Feature: Failure paths produce clear, actionable errors
  Expected/input errors exit with code 2 and a one-line actionable message on stderr.

  Scenario: An empty timestamp file yields no candidate events
    Given a placeholder video file
    And an empty manual timestamp file
    When I run detect with the manual detector
    Then the detect command fails with exit code 2
    And the error output mentions "no candidate events"

  Scenario: A missing video file is rejected before any work
    Given a manual timestamp file listing 3 made baskets
    When I run detect against a nonexistent video
    Then the detect command fails with exit code 2
    And the error output mentions "video not found"

  Scenario: An unknown detector name lists the available detectors
    Given a placeholder video file
    When I run detect with the "telepathy" detector
    Then the detect command fails with exit code 2
    And the error output mentions "manual"

  Scenario: Missing ffmpeg is reported with installation guidance
    Given a placeholder video file
    And a candidates file with 1 event already in the workdir
    And ffmpeg is not available
    When I run cut with 2.0 seconds pre-roll and 1.0 seconds post-roll
    Then the cut command fails with exit code 2
    And the error output mentions "ffmpeg"

  Scenario: The gemini detector without an API key explains what is needed
    Given a placeholder video file
    And no GEMINI_API_KEY in the environment
    When I run detect with the gemini detector
    Then the detect command fails with exit code 2
    And the error output mentions "GEMINI_API_KEY"
