Feature: Local VLM verify pass — rim candidates double-checked, footage never leaves the machine
  Stage two of the rim detector: a small local vision model (an Ollama runtime on
  localhost) is asked "is the ball passing through the hoop?" against cropped rim
  frames around each candidate, the same per-event verify shape as the gemini
  detector — confirmed events gain confidence, unconfirmed ones are kept for the
  human with low confidence. The pass is OPTIONAL: when no local runtime is
  listening, detection still succeeds and says the verify pass was skipped. The
  only endpoint ever contacted is the local one — footage never leaves the machine.

  Scenario: No local VLM runtime — detection still succeeds and notes the skip
    Given a synthetic rim video with ball drops through the rim at 6.2 and 15.2 seconds
    When I run detect with the rim detector
    Then the detect command succeeds
    And the candidates file contains 2 events
    And the output mentions "verify pass skipped"

  Scenario: A local VLM that confirms the makes marks the events verified
    Given a synthetic rim video with ball drops through the rim at 6.2 and 15.2 seconds
    And a scripted local VLM that answers yes
    When I run detect with the rim detector
    Then the detect command succeeds
    And the candidates file contains 2 events
    And candidate event 1 is marked verified
    And candidate event 1 has confidence of at least 0.8

  Scenario: A local VLM that denies keeps the events with low confidence
    Given a synthetic rim video with ball drops through the rim at 6.2 and 15.2 seconds
    And a scripted local VLM that answers no
    When I run detect with the rim detector
    Then the detect command succeeds
    And the candidates file contains 2 events
    And candidate event 1 is marked unverified
    And candidate event 1 has confidence below 0.5

  Scenario: A wordy denial still counts as a no
    Given a synthetic rim video with ball drops through the rim at 6.2 and 15.2 seconds
    And a scripted local VLM that answers "No, the ball is bouncing off the rim."
    When I run detect with the rim detector
    Then the detect command succeeds
    And candidate event 1 is marked unverified

  Scenario: The verify request carries cropped frames to the local endpoint only
    Given a synthetic rim video with ball drops through the rim at 6.2 and 15.2 seconds
    And a scripted local VLM that answers yes
    When I run detect with the rim detector
    Then the detect command succeeds
    And every scripted VLM request carried exactly one image

  Scenario: Skipping the verify pass asks the local VLM nothing
    Given a synthetic rim video with ball drops through the rim at 6.2 and 15.2 seconds
    And a scripted local VLM that answers yes
    When I run detect with the rim detector skipping the verify pass
    Then the detect command succeeds
    And the candidates file contains 2 events
    And the scripted local VLM received no requests

  Scenario: A local VLM that fails mid-run keeps unverified events instead of crashing
    Given a synthetic rim video with ball drops through the rim at 6.2 and 15.2 seconds
    And a scripted local VLM that errors on every ask
    When I run detect with the rim detector
    Then the detect command succeeds
    And the candidates file contains 2 events
    And candidate event 1 is marked unverified
