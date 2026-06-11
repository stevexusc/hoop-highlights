Feature: Identify players and pick whose highlights to produce
  Automatic player attribution is unsolved (research finding) — so the machine does
  what it can do reliably: spot the distinct moving clothing colors, show the human a
  roster with thumbnail evidence, let them pick one, and rank candidate events by that
  player's presence. The human confirm step remains the precision filter.

  Scenario: Scanning finds the distinct moving players
    Given a synthetic players video with a red player and a blue player
    When I run players scan
    Then the players command succeeds
    And the roster lists 2 players
    And the output mentions "red"
    And the output mentions "blue"
    And each roster player has at least 1 thumbnail

  Scenario: Picking a player by color records the selection
    Given a synthetic players video with a red player and a blue player
    And a scanned player roster
    When I pick the "red" player
    Then the pick command succeeds
    And the roster selection is "red"
    And the output mentions "rank"

  Scenario: Picking an unknown player explains what is available
    Given a synthetic players video with a red player and a blue player
    And a scanned player roster
    When I pick the "p99" player
    Then the pick command fails with exit code 2
    And the error output mentions "available"

  Scenario: Ranking marks events by the picked player's presence
    Given a synthetic players video where the red player leaves at halftime
    And a candidates file with events at 4.0 and 16.0 seconds
    And a scanned player roster
    And the red player is picked
    When I run rank
    Then the rank command succeeds
    And the ranking marks event 1 as "likely"
    And the ranking marks event 2 as "unlikely"
    And the output mentions "confirm"

  Scenario: Ranking without a picked player explains what to do
    Given a synthetic players video with a red player and a blue player
    And a candidates file with events at 4.0 and 16.0 seconds
    And a scanned player roster
    When I run rank
    Then the rank command fails with exit code 2
    And the error output mentions "pick"
