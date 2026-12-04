# Shortest distinct match can be used for selection from lists

When prompting the user to make a selection from a list, such as ticket ID, priority, etc., the user should be
permitted to use the shortest unique substring, starting from the first character to identify the intended
option. That is if a list is presented such as:
    low, medium, high, critical
only the first letter is needed to distinguish any option so that should suffice for making a selection.
The user may enter more characters if they like. The more characters they enter the more precise
the match is, albeit needlessly in this case.
Another example might be a list of tickets to edit or view:
    ab45c55a
    ab2c55ba
    2aaa4b66
    43ecc543
    4b34cd3d

entering a '2' is sufficient to identify the item 2aaa4b66. However, to select
one of the 'ab' tickets, the user will need to enter ab2 or ab4 in order to
distinguish the tickets.

## Adding Highlighting To Distinguish Matching Items

When the user begins entering the characters, the matching characters in
the list items should be highlighted to provide feedback to the user
so that they can see clearly the narrowing set of options that
are valid based on the substring match.

