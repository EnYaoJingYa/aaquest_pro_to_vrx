// v74 xrLocateHandJointsEXT, controller source, legacy Touch without curl.
// w9 is 1 << family after the stock dispatch (out-of-range IDs are > 5).
// s2 is trigger travel, s1 is the same 0.01 threshold used at 0x340094.
// Only choose a basis for the joint solver. No controller state is written.
.text
.p2align 2
.global vrx_controller_index
.type vrx_controller_index, %function
vrx_controller_index:
    movi d0, #0                  // displaced slide initialization
    cmp w9, #2                   // original Touch and JEDI only
    b.hi 1f
    fcmp s2, s1
    b.gt 2f                      // positive travel, ordered comparison
1:  b quest_index_state          // released, preserve pointing and resting
2:  b quest_index_on_trigger     // keep the native analog press and grip
.size vrx_controller_index, .-vrx_controller_index
