Feature: Human-confirm candidates and assemble the final reel
  The human is the attribution step: only confirmed clips (the target player's baskets)
  make the reel. Confirmation is a file move; assembly concatenates chronologically.

  Scenario: Confirmed clips are assembled into a single reel in order
    Given a synthetic game video
    And cut candidate clips for 3 events
    When I confirm clips 1 and 3
    And I run assemble
    Then the confirm command succeeds
    And the assemble command succeeds
    And the confirmed folder contains 2 clips
    And the reel file exists
    And the reel is about as long as the confirmed clips combined

  Scenario: Confirming all clips at once
    Given a synthetic game video
    And cut candidate clips for 3 events
    When I confirm all clips
    Then the confirm command succeeds
    And the confirmed folder contains 3 clips

  Scenario: Confirming a range of clips
    Given a synthetic game video
    And cut candidate clips for 3 events
    When I confirm clips 1 through 2
    Then the confirm command succeeds
    And the confirmed folder contains 2 clips

  Scenario: Assembling with no confirmed clips fails clearly
    Given a synthetic game video
    And cut candidate clips for 3 events
    When I run assemble
    Then the assemble command fails with exit code 2
    And the error output mentions "no confirmed clips"
