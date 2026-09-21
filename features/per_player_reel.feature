Feature: Keep motion presence hints separate from exact imported scorer labels
  CV motion/color association is a coarse presence hint; same-colored players merge.
  A scorekeeper/jersey label carried by the event is trusted attribution. Neither is a
  spotlight identity, and the human confirm step remains the precision filter.

  Scenario: Associating scores every roster color per candidate clip
    Given a synthetic players video where the red player leaves at halftime
    And a candidates file with events at 4.0 and 16.0 seconds
    And a scanned player roster
    When I associate clips with players
    Then the associate command succeeds
    And clip 1 is associated with the "red" player
    And clip 2 is not associated with the "red" player

  Scenario: Assembling only one player's confirmed clips by color
    Given a synthetic players video where the red player leaves at halftime
    And a candidates file with events at 4.0 and 16.0 seconds
    And a scanned player roster
    And the clips are associated with players
    And cut and confirmed clips for those candidates
    When I assemble the reel for player "red"
    Then the assemble command succeeds
    And the reel for "red" contains 1 clip

  Scenario: Assembling the whole team by default keeps current behaviour
    Given a synthetic players video where the red player leaves at halftime
    And a candidates file with events at 4.0 and 16.0 seconds
    And a scanned player roster
    And the clips are associated with players
    And cut and confirmed clips for those candidates
    When I assemble the reel for everyone
    Then the assemble command succeeds
    And the reel for "everyone" contains 2 clip

  Scenario: Assembling for an unknown player explains what is available
    Given a synthetic players video where the red player leaves at halftime
    And a candidates file with events at 4.0 and 16.0 seconds
    And a scanned player roster
    And the clips are associated with players
    And cut and confirmed clips for those candidates
    When I assemble the reel for player "p99"
    Then the assemble command fails with exit code 2
    And the error output mentions "available"
