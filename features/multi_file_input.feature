Feature: Phone-split recordings — several sequential files are one game
  Real phones split long recordings at ~4 GB / 30 min, so a full game arrives as
  3–4 sequential files. Passing several paths to --video (or repeating the flag)
  merges the parts into <workdir>/merged.mp4 before the normal single-file pipeline
  runs — losslessly (stream copy) when every part's encoding matches, re-encoded
  with a warning otherwise — so event timestamps stay continuous across the
  original file boundaries.

  Scenario: Detect over split parts produces a merged video and finds both events
    Given the burst game video split into 2 sequential parts
    And a manual timestamp file with makes at 3.0 and 14.0 seconds
    When I run detect with the manual detector on all parts
    Then the detect command succeeds
    And the candidates file contains 2 events
    And the merge manifest records mode "copy"

  Scenario: Matching parts are merged losslessly without re-encoding
    Given the burst game video split into 2 sequential parts
    And a manual timestamp file with makes at 3.0 and 14.0 seconds
    When I run detect with the manual detector on all parts
    Then the detect command succeeds
    And the output mentions "stream copy"
    And the merge manifest records mode "copy"

  Scenario: Re-running detect reuses the merged video without rewriting it
    Given the burst game video split into 2 sequential parts
    And a manual timestamp file with makes at 3.0 and 14.0 seconds
    When I run detect with the manual detector on all parts
    And I record the merged video's modification time
    And I run detect with the manual detector on all parts again
    Then the detect command succeeds
    And the output mentions "reusing merged"
    And the merged video's modification time is unchanged

  Scenario: Parts with mismatched encodings are re-encoded with a warning
    Given the burst game video split into 2 parts with different resolutions
    And a manual timestamp file with makes at 3.0 and 14.0 seconds
    When I run detect with the manual detector on all parts
    Then the detect command succeeds
    And the output mentions "re-encoding"
    And the merge manifest records mode "reencode"
    And the candidates file contains 2 events

  Scenario: A missing part fails before any merge work
    Given the burst game video split into 2 sequential parts
    And a nonexistent extra part
    And a manual timestamp file with makes at 3.0 and 14.0 seconds
    When I run detect with the manual detector on all parts
    Then the detect command fails with exit code 2
    And the error output mentions "not found"

  Scenario: Cut consumes the merged video so late events stay cuttable
    Given the burst game video split into 2 sequential parts
    And a manual timestamp file with makes at 3.0 and 14.0 seconds
    When I run detect with the manual detector on all parts
    And I run cut on all parts with default padding
    Then the cut command succeeds
    And the review folder contains 2 clips
    And review clip 2 is about 8 seconds long
