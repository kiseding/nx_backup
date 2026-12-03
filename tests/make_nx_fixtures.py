"""Run with the NX 2606 run_journal utility to create disposable example parts."""
import os
import traceback

import NXOpen
import NXOpen.Features
import NXOpen.GeometricUtilities


def main():
    root = os.environ["NXPARTBACKUP_FIXTURES"]
    session = NXOpen.Session.GetSession()
    log = os.path.join(root, "fixtures.log")
    try:
        for name, size in (("plate.prt", 25), ("other.prt", 50)):
            path = os.path.join(root, name)
            if os.path.exists(path):
                raise FileExistsError(path)
            part = session.Parts.NewDisplay(path, NXOpen.Part.Units.Millimeters)
            builder = part.Features.CreateBlockFeatureBuilder(NXOpen.Features.Feature.Null)
            try:
                builder.BooleanOption.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Create
                builder.SetOriginAndLengths(NXOpen.Point3d(0.0, 0.0, 0.0), str(size), "20", "10")
                builder.CommitFeature()
            finally:
                builder.Destroy()
            save = part.Save(NXOpen.BasePart.SaveComponents.FalseValue, NXOpen.BasePart.CloseAfterSave.FalseValue)
            try:
                if save.NumberUnsavedParts != 0:
                    raise RuntimeError(f"NX did not save {name}")
            finally:
                save.Dispose()
        report = "OK: created and saved two real NX parts\n"
    except Exception:
        report = traceback.format_exc()
    with open(log, "w", encoding="utf-8") as file:
        file.write(report)
    if report.startswith("Traceback"):
        raise RuntimeError(report)


if __name__ == "__main__":
    main()
