Feature: Large videos are accessed in windows and segments, never loaded whole
  Real games are 100 MB – 5 GB files. The audio detector scans the audio stream only,
  in segments whose scan results are cached in the workdir (so interrupted or repeated
  runs resume instead of rescanning), and --start/--end give direct access to any
  window of a long video without touching the rest.

  Scenario: Segmented scanning finds the same bursts across segment boundaries
    Given a synthetic game video with crowd-noise bursts at 5.5 and 14.5 seconds
    When I run detect with the audio detector and 8 second segments
    Then the detect command succeeds
    And the candidates file contains 2 events
    And each candidate event is within 1.0 seconds of a known burst

  Scenario: Re-running detect reuses cached segment scans
    Given a synthetic game video with crowd-noise bursts at 5.5 and 14.5 seconds
    When I run detect with the audio detector and 8 second segments
    And I run detect with the audio detector and 8 second segments again
    Then the detect command succeeds
    And the output mentions "cached"

  Scenario: A start/end window limits audio detection to that part of the video
    Given a synthetic game video with crowd-noise bursts at 5.5 and 14.5 seconds
    When I run detect with the audio detector from 10.0 to 20.0 seconds
    Then the detect command succeeds
    And the candidates file contains 1 events

  Scenario: A start/end window filters manual timestamps to that part of the video
    Given a synthetic game video
    And a manual timestamp file listing 3 made baskets
    When I run detect with the manual detector from 0.0 to 5.0 seconds
    Then the detect command succeeds
    And the candidates file contains 1 events
