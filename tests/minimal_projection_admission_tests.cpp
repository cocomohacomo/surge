#include "surge/minimal_projection_admission.hpp"
#include "test_support.hpp"
#include <cstdio>
#include <limits>
#include <string>
int main() {
  const std::string path = "minimal_projection_admission_test.journal"; std::remove(path.c_str());
  {
    surge::EventJournal journal(path); CHECK(journal.open());
    surge::MinimalProjectionAdmission admission(journal); CHECK(admission.recover());
    surge::MinimalProjectionEnvelope e;
    e.projection_id="projection-1"; e.idempotency_key="idem-1"; e.context_id="ctx";
    e.projector_profile_id="embedding-ja"; e.projector_profile_version="1"; e.inventory_revision=7;
    e.projection.information="柴犬"; e.projection.target_cluster="cluster-dog";
    e.projection.has_target_cluster=true; e.projection.distance=100.0;
    const auto first=admission.admit(e); CHECK(first.admitted && !first.duplicate);
    const auto duplicate=admission.admit(e); CHECK(duplicate.admitted && duplicate.duplicate);
    auto conflict=e; conflict.projection.information="秋田犬";
    const auto rejected=admission.admit(conflict); CHECK(!rejected.admitted && rejected.error=="PROJECTION_ID_REUSED");
    auto invalid=e; invalid.projection_id="nan"; invalid.idempotency_key="nan-key";
    invalid.projection.distance=std::numeric_limits<double>::quiet_NaN();
    CHECK(admission.admit(invalid).error=="DISTANCE_MUST_BE_FINITE");
    auto fresh=e; fresh.projection_id="projection-2"; fresh.idempotency_key="idem-2";
    fresh.projection.target_cluster.clear(); fresh.projection.has_target_cluster=false;
    fresh.projection.distance=0.0; CHECK(admission.admit(fresh).admitted);
    auto blank=fresh; blank.projection_id="blank"; blank.idempotency_key="blank-key";
    blank.projection.information=" \t\r\n";
    CHECK(admission.admit(blank).error=="INFORMATION_MUST_NOT_BE_BLANK");
    auto letters=fresh; letters.projection_id="projection-3"; letters.idempotency_key="idem-3";
    letters.projection.information="trn"; CHECK(admission.admit(letters).admitted);
  }
  {
    surge::EventJournal journal(path); CHECK(journal.open());
    surge::MinimalProjectionAdmission recovered(journal); CHECK(recovered.recover());
    CHECK(recovered.projection_count()==3);
    CHECK(recovered.contains_projection("projection-1"));
    CHECK(recovered.contains_projection("projection-2"));
    CHECK(recovered.contains_projection("projection-3"));
  }
  std::remove(path.c_str()); return 0;
}
