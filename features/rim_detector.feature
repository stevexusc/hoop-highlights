Feature: Rim detector — tracked ball trajectories through a fixed rim gate
  IDEA-001's frame audit of real fixed-camera footage found that a 10 fps
  colour-seeded scan of the rim region located every verified make (6/6) while
  the audio detector found 4/6 with ±5 s jitter. This detector promotes that
  diagnostic to a first-class detector, then filters it by compact ball shape,
  scale, motion continuity, and a downward crossing through the rim centre. It is
  stdlib + ffmpeg pixel math only, with no ML dependencies. The rim region is
  a one-time per-camera setup, supplied with
  --rim x,y,w,h.

  Scenario: A ball dropping through the rim region becomes candidate events at the right times
    Given a synthetic rim video with ball drops through the rim at 6.2 and 15.2 seconds
    When I run detect with the rim detector
    Then the detect command succeeds
    And the candidates file contains 2 events
    And each candidate event is within 1.0 seconds of a known drop

  Scenario: Orange motion outside the rim region never triggers events
    Given a synthetic rim video where the ball never enters the rim region
    When I run detect with the rim detector
    Then the detect command fails with exit code 2
    And the error output mentions "no candidate events"

  Scenario: The rim detector requires the rim region flag
    Given a synthetic game video
    When I run detect with the rim detector
    Then the detect command fails with exit code 2
    And the error output mentions "--rim"

  Scenario: A malformed rim region is an actionable error
    Given a synthetic game video
    When I run detect with the rim detector and rim region "oops,1,2"
    Then the detect command fails with exit code 2
    And the error output mentions "x,y,w,h"

  Scenario: A rim region outside the video frame is an actionable error
    Given a synthetic rim video with ball drops through the rim at 6.2 and 15.2 seconds
    When I run detect with the rim detector and rim region "300,200,100,100"
    Then the detect command fails with exit code 2
    And the error output mentions "outside"

  Scenario: Re-running a rim detect reuses cached segment scans
    Given a synthetic rim video with ball drops through the rim at 6.2 and 15.2 seconds
    When I run detect with the rim detector in 8 second segments
    And I run detect with the rim detector in 8 second segments again
    Then the detect command succeeds
    And the output mentions "cached"

  Scenario: A start/end window limits rim detection to that part of the video
    Given a synthetic rim video with ball drops through the rim at 6.2 and 15.2 seconds
    When I run detect with the rim detector from 10.0 to 20.0 seconds
    Then the detect command succeeds
    And the candidates file contains 1 events

  Scenario: Rim events keep enough tail to include the completed shot
    Given a synthetic rim video with ball drops through the rim at 6.2 and 15.2 seconds
    And a candidates file with a rim event at 6.2 seconds
    When I run cut with default padding
    Then the cut command succeeds
    And review clip 1 is about 8 seconds long
