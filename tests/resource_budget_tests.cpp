#include "surge/resource_budget.hpp"
#include "test_support.hpp"
#include <limits>
#include <string>
#include <utility>

int main() {
  using namespace surge;
  constexpr std::size_t kMiB = 1024U * 1024U;
  const ResourceBudgetLimits defaults;
  CHECK(defaults.total_byte_limit == 200U * kMiB);
  ResourceBudget budget({1024, 512, 10, 4, 8, 32});
  std::string error;
  ResourceLease resident;
  CHECK(budget.try_acquire(ResourceKind::ResidentBytes, 768, resident, error));
  CHECK(budget.snapshot().used[0] == 768);
  CHECK(!budget.try_acquire(ResourceKind::ResidentBytes, 1, resident, error));
  CHECK(error == "RESOURCE_LEASE_ALREADY_ACTIVE");
  CHECK(budget.snapshot().used[0] == 768);
  ResourceLease too_large;
  CHECK(!budget.try_acquire(ResourceKind::ResidentBytes, 257, too_large, error));
  CHECK(error == "RESOURCE_BUDGET_EXCEEDED");
  {
    ResourceLease transient;
    CHECK(budget.try_acquire(ResourceKind::TransientBytes, 512, transient, error));
    ResourceLease moved(std::move(transient));
    CHECK(!transient && moved);
    CHECK(budget.snapshot().used[1] == 512);
  }
  CHECK(budget.snapshot().used[1] == 0);
  ResourceLease overflow;
  CHECK(!budget.try_acquire(ResourceKind::RetainedEvents,
      std::numeric_limits<std::size_t>::max(), overflow, error));
  CHECK(budget.snapshot().used[2] == 0);
  resident.reset();
  CHECK(budget.snapshot().used[0] == 0);
  ResourceLease partial;
  CHECK(budget.try_acquire(ResourceKind::ResidentBytes, 400, partial, error));
  CHECK(partial.amount() == 400);
  CHECK(!partial.shrink(401));
  CHECK(budget.snapshot().used[0] == 400);
  CHECK(partial.shrink(150));
  CHECK(partial.amount() == 250);
  CHECK(budget.snapshot().used[0] == 250);
  CHECK(partial.grow(100, error));
  CHECK(partial.amount() == 350);
  CHECK(budget.snapshot().used[0] == 350);
  CHECK(partial.shrink(350));
  CHECK(!partial);
  CHECK(budget.snapshot().used[0] == 0);
  CHECK(partial.shrink(0));

  // The temporary edge profile caps ResidentBytes + TransientBytes
  // together at 200 MiB, rather than allowing each category 200 MiB.
  ResourceBudget edge_budget(ResourceBudgetLimits::temporary_edge_200mb());
  ResourceLease edge_resident;
  ResourceLease edge_transient;
  CHECK(edge_budget.try_acquire(ResourceKind::ResidentBytes,
      150U * kMiB, edge_resident, error));
  CHECK(edge_budget.try_acquire(ResourceKind::TransientBytes,
      50U * kMiB, edge_transient, error));
  const auto edge_snapshot = edge_budget.snapshot();
  CHECK(edge_snapshot.total_byte_used == 200U * kMiB);
  CHECK(edge_snapshot.total_byte_limit == 200U * kMiB);
  CHECK(!edge_resident.grow(1, error));
  CHECK(error == "RESOURCE_TOTAL_BYTE_BUDGET_EXCEEDED");
  CHECK(edge_resident.amount() == 150U * kMiB);
  ResourceLease over_edge;
  CHECK(!edge_budget.try_acquire(ResourceKind::TransientBytes,
      1, over_edge, error));
  CHECK(error == "RESOURCE_TOTAL_BYTE_BUDGET_EXCEEDED");
  edge_transient.reset();
  CHECK(edge_budget.try_acquire(ResourceKind::TransientBytes,
      1U * kMiB, over_edge, error));
  CHECK(edge_budget.snapshot().total_byte_used == 151U * kMiB);

  return 0;
}
