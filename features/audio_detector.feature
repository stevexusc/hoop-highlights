Feature: Audio-peak detector finds loud moments automatically
  The research identified audio energy spikes (crowd cheers, buzzer) as the cheapest
  automatic detection signal. The audio detector extracts a loudness timeline with ffmpeg
  and emits a candidate event at each sustained peak — no ML dependencies, fully automatic.

  Scenario: Crowd-noise bursts become candidate events at the right times
    Given a synthetic game video with crowd-noise bursts at 5.5 and 14.5 seconds
    When I run detect with the audio detector
    Then the detect command succeeds
    And the candidates file contains 2 events
    And each candidate event is within 1.0 seconds of a known burst

  Scenario: A video with flat audio yields no candidates and says so
    Given a synthetic game video
    When I run detect with the audio detector
    Then the detect command fails with exit code 2
    And the error output mentions "no candidate events"
