Feature: Detect candidate made-basket events and cut padded clips
  The machine over-generates candidate moments (high recall); a human filters later.
  Detection is pluggable; the manual detector reads scorekeeper/scorebook timestamps.

  Scenario: Manual timestamps produce padded candidate clips
    Given a synthetic game video
    And a manual timestamp file listing 3 made baskets
    When I run detect with the manual detector
    And I run cut with 2.0 seconds pre-roll and 1.0 seconds post-roll
    Then the detect command succeeds
    And the cut command succeeds
    And the candidates file contains 3 events
    And the review folder contains 3 clips
    And each review clip is about 3.0 seconds long

  Scenario: Timestamps in mm:ss format are understood
    Given a synthetic game video
    And a manual timestamp file using mm:ss times
    When I run detect with the manual detector
    Then the detect command succeeds
    And the candidates file contains 2 events

  Scenario: Events past the end of the video are skipped with a warning
    Given a synthetic game video
    And a manual timestamp file with one valid time and one time past the video end
    When I run detect with the manual detector
    And I run cut with 2.0 seconds pre-roll and 1.0 seconds post-roll
    Then the cut command succeeds
    And the review folder contains 1 clips
    And the output warns about a skipped event

  Scenario: The stub detector yields deterministic events without reading the video
    Given a synthetic game video
    When I run detect with the stub detector
    Then the detect command succeeds
    And the candidates file contains 2 events
