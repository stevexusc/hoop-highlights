Feature: Associate clips with players and assemble a per-player reel
  Detection finds candidate baskets; this feature records WHICH player(s) each clip is
  associated with, then assembles one player's reel. Two honest sources: a CV PRESENCE
  HINT (every roster color's motion share per clip — same-colored players still merge),
  and an EXACT attribution carried from the input (a scorekeeper/jersey label), which is
  the reliable per-player path. The human confirm step remains the precision filter.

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
