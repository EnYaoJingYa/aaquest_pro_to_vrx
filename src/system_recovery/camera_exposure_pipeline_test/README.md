# Exposure arithmetic pipeline fixture

The fixture composes exact original decoder and numeric bounds excerpts with
the existing pinned encoder in the sibling `camera_exposure` directory.
It does not copy the encoder. The wrapper is for tests only; it is not a
production endpoint, service or package input.

From the project root, run:

    python -B src/system_recovery/camera_exposure_pipeline_test/run_pipeline_test.py --run-id exposure-pipeline-1 --sdk-root PATH_TO_PINNED_WINDOWS_SDK

The command compiles two identical Android AArch64 test objects and compiles
and executes a Windows x64 harness with synthetic inputs. It tests malformed
counts, invalid numbers, asymmetry, bounds on the second stereo lane,
short output, and all-or-nothing results. Only a new project `out` directory
is written. No firmware image, camera feed, calibration, IPC, or device
is read or written.

Both decoder and encoder names were previously found in the current manual
SYSTEM_EXT B base camera backend. The recorded ELF SHA and name observation
are comparison evidence only. They do not prove equality of machine code,
full library reconstruction, or runtime behavior.
