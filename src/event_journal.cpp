#include "surge/event_journal.hpp"
#include "surge/snapshot.hpp"
#include "surge/sha256.hpp"
#include <algorithm>
#include <array>
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <limits>
#include <sstream>
#include <utility>
#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#else
#include <fcntl.h>
#include <sys/file.h>
#include <unistd.h>
#endif

namespace surge {
namespace {
constexpr char kMagic[] = "SURGEJ1\n";
constexpr char kMagicV2[] = "SURGEJ2\n";
constexpr std::uint32_t kMaxFrame = 16U * 1024U * 1024U;
constexpr std::size_t kIdentityEntryOverheadBytes = 128U;

bool add_identity_cost(std::size_t current, const std::string& key,
                       const std::string& value, std::size_t& next) {
  const auto overhead = kIdentityEntryOverheadBytes;
  if (key.size() > std::numeric_limits<std::size_t>::max() - overhead)
    return false;
  const auto first = overhead + key.size();
  if (value.size() > std::numeric_limits<std::size_t>::max() - first)
    return false;
  const auto cost = first + value.size();
  if (cost > std::numeric_limits<std::size_t>::max() - current)
    return false;
  next = current + cost;
  return true;
}

// Paths are UTF-8 on every platform, as in SnapshotStore. The narrow Windows
// file APIs would read them in the ANSI code page and break Japanese folders.
std::filesystem::path native_path(const std::string& value) {
  return std::filesystem::u8path(value);
}

bool sync_file_to_stable_storage(const std::string& path) {
#ifdef _WIN32
  HANDLE file = CreateFileW(native_path(path).c_str(), GENERIC_WRITE,
      FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr, OPEN_EXISTING,
      FILE_ATTRIBUTE_NORMAL, nullptr);
  if (file == INVALID_HANDLE_VALUE) return false;
  const BOOL ok = FlushFileBuffers(file);
  CloseHandle(file);
  return ok != 0;
#else
  const int fd = ::open(path.c_str(), O_WRONLY);
  if (fd < 0) return false;
  const int result = ::fsync(fd);
  ::close(fd);
  return result == 0;
#endif
}
bool sync_parent_directory(const std::string& path) {
#ifdef _WIN32
  (void)path;
  return true;
#else
  auto parent = native_path(path).parent_path();
  if (parent.empty()) parent = ".";
  const int fd = ::open(parent.c_str(), O_RDONLY | O_DIRECTORY);
  if (fd < 0) return false;
  const int result = ::fsync(fd);
  ::close(fd);
  return result == 0;
#endif
}

std::uint32_t crc32(const std::string& data) {
  std::uint32_t crc = 0xFFFFFFFFU;
  for (unsigned char byte : data) {
    crc ^= byte;
    for (int bit = 0; bit < 8; ++bit)
      crc = (crc >> 1U) ^ (0xEDB88320U & (0U - (crc & 1U)));
  }
  return ~crc;
}
std::uint32_t get_u32(const char* bytes) {
  std::uint32_t value = 0;
  for (int i = 0; i < 4; ++i)
    value |= static_cast<std::uint32_t>(static_cast<unsigned char>(bytes[i])) << (i * 8);
  return value;
}
// True if an intact COMMIT frame starts anywhere in these bytes. COMMIT is
// written only after everything before it is durable, so damage in front of
// one is real corruption, while damage with none behind it is a write that a
// crash or power cut interrupted.
bool contains_commit_frame(const std::string& bytes) {
  static const std::string kStart = "C \"";
  for (auto at = bytes.find(kStart, 4); at != std::string::npos; at = bytes.find(kStart, at + 1)) {
    const std::size_t length = get_u32(bytes.data() + at - 4);
    if (length > kMaxFrame || length > bytes.size() - at || bytes.size() - at - length < 4) continue;
    if (get_u32(bytes.data() + at + length) == crc32(bytes.substr(at, length))) return true;
  }
  return false;
}
void put_u32(std::ostream& out, std::uint32_t value) {
  for (int i = 0; i < 4; ++i) out.put(static_cast<char>((value >> (i * 8)) & 0xFFU));
}
std::string request_fingerprint(const std::string& tx, std::uint64_t version,
                                const std::vector<JournalEvent>& events) {
  // Stable non-cryptographic FNV-1a fingerprint for idempotency comparison only.
  std::uint64_t h = 1469598103934665603ULL;
  auto mix = [&h](const std::string& s) {
    for (unsigned char c : s) { h ^= c; h *= 1099511628211ULL; }
    h ^= 0xFFU; h *= 1099511628211ULL;
  };
  mix(tx); mix(std::to_string(version));
  for (const auto& e : events) { mix(e.event_id); mix(e.kind); mix(e.payload); }
  std::ostringstream out; out << std::hex << std::setw(16) << std::setfill('0') << h;
  return out.str();
}
std::string begin_frame(const std::string& tx, const std::string& idem,
                        std::uint64_t expected, const std::string& fingerprint) {
  std::ostringstream out;
  out << "B " << std::quoted(tx) << ' ' << std::quoted(idem) << ' '
      << expected << ' ' << std::quoted(fingerprint);
  return out.str();
}
std::string event_frame(const std::string& tx, const JournalEvent& e) {
  std::ostringstream out;
  out << "E " << std::quoted(tx) << ' ' << std::quoted(e.event_id) << ' '
      << std::quoted(e.kind) << ' ' << std::quoted(e.payload);
  return out.str();
}
std::string commit_frame(const std::string& tx, std::uint64_t version,
                         std::size_t count, const std::string& fingerprint) {
  std::ostringstream out;
  out << "C " << std::quoted(tx) << ' ' << version << ' ' << count << ' '
      << std::quoted(fingerprint);
  return out.str();
}

bool append_header_token(std::string& out, const std::string& token) {
  if (token.size() > kMaxFrame - std::min<std::size_t>(kMaxFrame, out.size()))
    return false;
  out.append(token);
  return out.size() <= kMaxFrame;
}
bool append_header_quoted(std::string& out, const std::string& value) {
  std::ostringstream quoted;
  quoted << std::quoted(value);
  return append_header_token(out, quoted.str());
}
bool encode_checkpoint_header(
    std::uint64_t base_version, const std::string& context_id,
    const std::string& digest,
    const std::map<std::string, std::string>& idempotency,
    const std::map<std::string, std::string>& transactions,
    const std::set<std::string>& event_ids,
    std::string& output) {
  output = "H ";
  auto number = [&](std::uint64_t value) {
    return append_header_token(output, std::to_string(value));
  };
  auto count = [&](std::size_t value) {
    return append_header_token(output, std::to_string(value));
  };
  auto space = [&]() { return append_header_token(output, " "); };
  if (context_id.empty() || digest.size() != 64 ||
      idempotency.size() != transactions.size() ||
      !number(base_version) || !space() ||
      !append_header_quoted(output, context_id) || !space() ||
      !append_header_quoted(output, digest) || !space() ||
      !count(idempotency.size())) return false;
  for (const auto& item : idempotency)
    if (!space() || !append_header_quoted(output, item.first) || !space() ||
        !append_header_quoted(output, item.second)) return false;
  if (!space() || !count(transactions.size())) return false;
  for (const auto& item : transactions)
    if (!space() || !append_header_quoted(output, item.first) || !space() ||
        !append_header_quoted(output, item.second)) return false;
  if (!space() || !count(event_ids.size())) return false;
  for (const auto& item : event_ids)
    if (!space() || !append_header_quoted(output, item)) return false;
  return output.size() <= kMaxFrame;
}
bool decode_checkpoint_header(
    const std::string& payload, std::uint64_t& base_version,
    std::string& context_id, std::string& digest,
    std::map<std::string, std::string>& idempotency,
    std::map<std::string, std::string>& transactions,
    std::set<std::string>& event_ids,
    std::size_t max_identity_bytes, std::size_t& identity_memory_bytes) {
  std::istringstream in(payload);
  char type = 0;
  std::size_t count = 0;
  if (!(in >> type >> base_version >> std::quoted(context_id) >>
        std::quoted(digest) >> count) || type != 'H' ||
      context_id.empty() || !is_valid_utf8(context_id) ||
      digest.size() != 64 || count > kMaxFrame / 8) return false;
  for (char c : digest)
    if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) return false;
  identity_memory_bytes = 0;
  for (std::size_t i = 0; i < count; ++i) {
    std::string key, fingerprint;
    std::size_t next_bytes = 0;
    if (!(in >> std::quoted(key) >> std::quoted(fingerprint)) ||
        key.empty() || fingerprint.empty() ||
        !add_identity_cost(identity_memory_bytes, key, fingerprint, next_bytes) ||
        (max_identity_bytes && next_bytes > max_identity_bytes) ||
        !idempotency.emplace(key, fingerprint).second) return false;
    identity_memory_bytes = next_bytes;
  }
  if (!(in >> count) || count > kMaxFrame / 8) return false;
  for (std::size_t i = 0; i < count; ++i) {
    std::string tx, fingerprint;
    std::size_t next_bytes = 0;
    if (!(in >> std::quoted(tx) >> std::quoted(fingerprint)) ||
        tx.empty() || fingerprint.empty() ||
        !add_identity_cost(identity_memory_bytes, tx, fingerprint, next_bytes) ||
        (max_identity_bytes && next_bytes > max_identity_bytes) ||
        !transactions.emplace(tx, fingerprint).second) return false;
    identity_memory_bytes = next_bytes;
  }
  if (idempotency.size() != transactions.size() ||
      !(in >> count) || count > kMaxFrame / 4) return false;
  for (std::size_t i = 0; i < count; ++i) {
    std::string id;
    std::size_t next_bytes = 0;
    if (!(in >> std::quoted(id)) || id.empty() ||
        !add_identity_cost(identity_memory_bytes, id, {}, next_bytes) ||
        (max_identity_bytes && next_bytes > max_identity_bytes) ||
        !event_ids.emplace(id).second) return false;
    identity_memory_bytes = next_bytes;
  }
  std::string extra;
  return !(in >> extra);
}
bool atomic_replace_file(const std::string& source,
                         const std::string& destination) {
#ifdef _WIN32
  return MoveFileExW(native_path(source).c_str(), native_path(destination).c_str(),
      MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH) != 0;
#else
  return ::rename(source.c_str(), destination.c_str()) == 0;
#endif
}
bool copy_file_durable(const std::string& source,
                       const std::string& destination) {
  std::error_code ec;
  std::filesystem::copy_file(native_path(source), native_path(destination),
      std::filesystem::copy_options::overwrite_existing, ec);
  return !ec && sync_file_to_stable_storage(destination);
}
}  // namespace

EventJournal::EventJournal(std::string path) : path_(std::move(path)) {}

EventJournal::EventJournal(std::string path, EventJournalLimits limits)
    : path_(std::move(path)), limits_(limits) {}

EventJournal::EventJournal(std::string path, AppendFrameGate append_frame_gate)
    : path_(std::move(path)), append_frame_gate_(std::move(append_frame_gate)) {}

EventJournal::EventJournal(std::string path, AppendFrameGate append_frame_gate,
                           SyncFrameGate sync_frame_gate)
    : path_(std::move(path)), append_frame_gate_(std::move(append_frame_gate)),
      sync_frame_gate_(std::move(sync_frame_gate)) {}

EventJournal::~EventJournal() { release_writer_lock(); }

bool EventJournal::acquire_writer_lock() {
  const auto lock_path = path_ + ".lock";
#ifdef _WIN32
  HANDLE handle = CreateFileW(native_path(lock_path).c_str(), GENERIC_READ | GENERIC_WRITE,
      0, nullptr, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
  if (handle == INVALID_HANDLE_VALUE) {
    last_error_ = GetLastError() == ERROR_SHARING_VIOLATION
        ? "JOURNAL_WRITER_LOCKED" : "JOURNAL_WRITER_LOCK_ERROR";
    return false;
  }
  lock_handle_ = reinterpret_cast<std::intptr_t>(handle);
#else
  const int fd = ::open(lock_path.c_str(), O_CREAT | O_RDWR, 0600);
  if (fd < 0) { last_error_ = "JOURNAL_WRITER_LOCK_ERROR"; return false; }
  if (::flock(fd, LOCK_EX | LOCK_NB) != 0) {
    ::close(fd);
    last_error_ = "JOURNAL_WRITER_LOCKED";
    return false;
  }
  lock_handle_ = static_cast<std::intptr_t>(fd);
#endif
  return true;
}

void EventJournal::release_writer_lock() {
  if (lock_handle_ == -1) return;
#ifdef _WIN32
  CloseHandle(reinterpret_cast<HANDLE>(lock_handle_));
#else
  const int fd = static_cast<int>(lock_handle_);
  ::flock(fd, LOCK_UN);
  ::close(fd);
#endif
  lock_handle_ = -1;
}

bool EventJournal::open() {
  std::lock_guard<std::mutex> lock(mutex_);
  if (opened_) return true;
  std::error_code ec;
  const auto parent = native_path(path_).parent_path();
  if (!parent.empty()) std::filesystem::create_directories(parent, ec);
  if (ec) { last_error_ = "JOURNAL_DIRECTORY_ERROR"; return false; }
  if (lock_handle_ == -1 && !acquire_writer_lock()) return false;
  if (!std::filesystem::exists(native_path(path_))) {
    std::ofstream create(native_path(path_), std::ios::binary | std::ios::out);
    if (!create) { last_error_ = "JOURNAL_CREATE_ERROR"; release_writer_lock(); return false; }
    create.write(kMagic, static_cast<std::streamsize>(sizeof(kMagic) - 1));
    create.flush();
    if (!create) { last_error_ = "JOURNAL_HEADER_WRITE_ERROR"; release_writer_lock(); return false; }
    create.close();
    if (!sync_file_to_stable_storage(path_) || !sync_parent_directory(path_)) {
      last_error_ = "JOURNAL_HEADER_SYNC_ERROR"; release_writer_lock(); return false;
    }
  }
  if (!recover()) { release_writer_lock(); return false; }
  opened_ = true;
  return true;
}

bool EventJournal::append_frame(const std::string& payload, bool sync) {
  if (payload.size() > kMaxFrame) { last_error_ = "JOURNAL_FRAME_TOO_LARGE"; return false; }
  if (append_frame_gate_) {
    try {
      if (!append_frame_gate_(append_frame_count_)) {
        last_error_ = "JOURNAL_INJECTED_APPEND_FAILURE";
        return false;
      }
    } catch (...) {
      last_error_ = "JOURNAL_APPEND_GATE_EXCEPTION";
      return false;
    }
  }
  std::ofstream out(native_path(path_), std::ios::binary | std::ios::app);
  if (!out) { last_error_ = "JOURNAL_OPEN_APPEND_ERROR"; return false; }
  put_u32(out, static_cast<std::uint32_t>(payload.size()));
  out.write(payload.data(), static_cast<std::streamsize>(payload.size()));
  put_u32(out, crc32(payload));
  out.flush();
  if (!out) { last_error_ = "JOURNAL_WRITE_ERROR"; return false; }
  out.close();
  if (sync_frame_gate_) {
    try {
      if (!sync_frame_gate_(append_frame_count_)) {
        last_error_ = "JOURNAL_INJECTED_SYNC_FAILURE";
        return false;
      }
    } catch (...) {
      last_error_ = "JOURNAL_SYNC_GATE_EXCEPTION";
      return false;
    }
  }
  if (sync && !sync_file_to_stable_storage(path_)) {
    last_error_ = "JOURNAL_SYNC_ERROR";
    return false;
  }
  ++append_frame_count_;
  return true;
}

bool EventJournal::recover() {
  state_version_ = 0;
  checkpoint_base_state_version_ = 0;
  checkpoint_context_id_.clear();
  checkpoint_snapshot_digest_.clear();
  compacted_ = false;
  append_frame_count_ = 0;
  retained_payload_bytes_ = 0;
  identity_memory_bytes_ = 0;
  events_.clear(); idempotency_.clear(); transaction_ids_.clear(); event_ids_.clear();
  std::ifstream in(native_path(path_), std::ios::binary);
  if (!in) { last_error_ = "JOURNAL_OPEN_READ_ERROR"; return false; }
  std::array<char, sizeof(kMagic) - 1> magic{};
  in.read(magic.data(), static_cast<std::streamsize>(magic.size()));
  const std::string magic_value(magic.data(), magic.size());
  if (!in || (magic_value != std::string(kMagic, sizeof(kMagic)-1) &&
              magic_value != std::string(kMagicV2, sizeof(kMagicV2)-1))) {
    last_error_ = "JOURNAL_HEADER_INVALID"; return false;
  }
  compacted_ = magic_value == std::string(kMagicV2, sizeof(kMagicV2)-1);
  bool checkpoint_header_seen = !compacted_;
  struct Pending {
    std::string idem, fingerprint;
    std::uint64_t expected{};
    std::vector<JournalEvent> events;
    std::streamoff begin_offset{};
  };
  std::map<std::string, Pending> pending;
  bool truncated_tail = false;
  std::streamoff truncate_at = 0;
  std::string damage;
  for (;;) {
    const auto frame_start = in.tellg();
    char length_bytes[4]{};
    in.read(length_bytes, 4);
    const auto length_read = in.gcount();
    if (length_read == 0 && in.eof()) break;
    if (length_read != 4) {
      truncated_tail = true; truncate_at = static_cast<std::streamoff>(frame_start); break;
    }
    const std::uint32_t length = get_u32(length_bytes);
    if (length == 0 || length > kMaxFrame) {  // zero: space the crash left unwritten
      damage = "JOURNAL_FRAME_LENGTH_INVALID";
      truncated_tail = true; truncate_at = static_cast<std::streamoff>(frame_start); break;
    }
    std::string payload(length, '\0');
    in.read(payload.data(), static_cast<std::streamsize>(length));
    if (in.gcount() != static_cast<std::streamsize>(length)) {
      damage = "JOURNAL_FRAME_LENGTH_INVALID";
      truncated_tail = true; truncate_at = static_cast<std::streamoff>(frame_start); break;
    }
    char crc_bytes[4]{};
    in.read(crc_bytes, 4);
    if (in.gcount() != 4) {
      truncated_tail = true; truncate_at = static_cast<std::streamoff>(frame_start); break;
    }
    if (get_u32(crc_bytes) != crc32(payload)) {
      damage = "JOURNAL_CHECKSUM_MISMATCH@" + std::to_string(static_cast<long long>(frame_start));
      truncated_tail = true; truncate_at = static_cast<std::streamoff>(frame_start); break;
    }
    std::istringstream frame(payload);
    char type = 0; frame >> type;
    if (type == 'H') {
      if (!compacted_ || checkpoint_header_seen || !pending.empty() ||
          !events_.empty() || state_version_ != 0 ||
          !decode_checkpoint_header(payload, checkpoint_base_state_version_,
              checkpoint_context_id_, checkpoint_snapshot_digest_,
              idempotency_, transaction_ids_, event_ids_,
              limits_.max_identity_bytes, identity_memory_bytes_)) {
        last_error_ = "JOURNAL_CHECKPOINT_HEADER_INVALID";
        return false;
      }
      if (limits_.max_transactions &&
          transaction_ids_.size() > limits_.max_transactions) {
        last_error_ = "JOURNAL_RESOURCE_LIMIT_EXCEEDED";
        return false;
      }
      state_version_ = checkpoint_base_state_version_;
      checkpoint_header_seen = true;
    } else if (!checkpoint_header_seen) {
      last_error_ = "JOURNAL_CHECKPOINT_HEADER_MISSING";
      return false;
    } else if (type == 'B') {
      std::string tx, idem, fingerprint; std::uint64_t expected = 0;
      if (!(frame >> std::quoted(tx) >> std::quoted(idem) >> expected >> std::quoted(fingerprint)) ||
          tx.empty() || idem.empty() || fingerprint.empty() || pending.count(tx)) {
        last_error_ = "JOURNAL_BEGIN_RECORD_INVALID"; return false;
      }
      pending.emplace(tx, Pending{idem, fingerprint, expected, {}, static_cast<std::streamoff>(frame_start)});
    } else if (type == 'E') {
      std::string tx; JournalEvent event;
      if (!(frame >> std::quoted(tx) >> std::quoted(event.event_id) >>
            std::quoted(event.kind) >> std::quoted(event.payload)) ||
          !pending.count(tx) || event.event_id.empty() || event.kind.empty()) {
        last_error_ = "JOURNAL_EVENT_RECORD_INVALID"; return false;
      }
      pending.at(tx).events.push_back(std::move(event));
    } else if (type == 'C') {
      std::string tx, fingerprint; std::uint64_t version = 0; std::size_t count = 0;
      if (!(frame >> std::quoted(tx) >> version >> count >> std::quoted(fingerprint)) ||
          !pending.count(tx)) {
        last_error_ = "JOURNAL_COMMIT_RECORD_INVALID"; return false;
      }
      auto p = pending.at(tx);
      if (p.expected != state_version_ || version != state_version_ + 1 ||
          p.events.size() != count || p.fingerprint != fingerprint ||
          request_fingerprint(tx, p.expected, p.events) != p.fingerprint ||
          idempotency_.count(p.idem) || transaction_ids_.count(tx)) {
        last_error_ = "JOURNAL_COMMIT_INVARIANT_FAILED"; return false;
      }
      std::size_t added_payload_bytes = 0;
      std::size_t next_identity_bytes = identity_memory_bytes_;
      if (!add_identity_cost(next_identity_bytes, p.idem, p.fingerprint, next_identity_bytes) ||
          !add_identity_cost(next_identity_bytes, tx, p.fingerprint, next_identity_bytes)) {
        last_error_ = "JOURNAL_RESOURCE_LIMIT_EXCEEDED"; return false;
      }
      for (const auto& event : p.events) {
        if (event_ids_.count(event.event_id)) { last_error_ = "JOURNAL_EVENT_ID_DUPLICATE"; return false; }
        if (event.payload.size() > std::numeric_limits<std::size_t>::max() - added_payload_bytes) {
          last_error_ = "JOURNAL_RESOURCE_LIMIT_EXCEEDED"; return false;
        }
        added_payload_bytes += event.payload.size();
        std::size_t next_bytes = 0;
        if (!add_identity_cost(next_identity_bytes, event.event_id, {}, next_bytes)) {
          last_error_ = "JOURNAL_RESOURCE_LIMIT_EXCEEDED"; return false;
        }
        next_identity_bytes = next_bytes;
      }
      if ((limits_.max_identity_bytes && next_identity_bytes > limits_.max_identity_bytes) ||
          (limits_.max_events && p.events.size() > limits_.max_events -
              std::min(limits_.max_events, events_.size())) ||
          (limits_.max_payload_bytes && added_payload_bytes > limits_.max_payload_bytes -
              std::min(limits_.max_payload_bytes, retained_payload_bytes_)) ||
          (limits_.max_transactions && transaction_ids_.size() >= limits_.max_transactions)) {
        last_error_ = "JOURNAL_RESOURCE_LIMIT_EXCEEDED"; return false;
      }
      for (auto event : p.events) {
        event.state_version = version;
        events_.push_back(std::move(event));
        event_ids_.insert(events_.back().event_id);
      }
      retained_payload_bytes_ += added_payload_bytes;
      identity_memory_bytes_ = next_identity_bytes;
      idempotency_[p.idem] = p.fingerprint;
      transaction_ids_[tx] = p.fingerprint;
      state_version_ = version;
      pending.erase(tx);
    } else {
      last_error_ = "JOURNAL_RECORD_TYPE_INVALID"; return false;
    }
  }
  if (!checkpoint_header_seen) {
    last_error_ = damage.empty() ? "JOURNAL_CHECKPOINT_HEADER_MISSING" : damage;
    return false;
  }
  if (!damage.empty()) {
    in.clear();
    in.seekg(truncate_at);
    std::ostringstream rest;
    rest << in.rdbuf();
    if (contains_commit_frame(rest.str())) { last_error_ = damage; return false; }
    // Nothing committed is lost, but keep the removed bytes for inspection.
    std::ofstream torn(native_path(path_ + ".torn"), std::ios::binary | std::ios::trunc);
    torn << rest.str();
    torn.close();
    if (!torn || !sync_file_to_stable_storage(path_ + ".torn")) {
      last_error_ = "JOURNAL_TORN_TAIL_SAVE_ERROR"; return false;
    }
  }
  if (!pending.empty()) {
    for (const auto& item : pending) {
      if (!truncated_tail || item.second.begin_offset < truncate_at) {
        truncated_tail = true;
        truncate_at = item.second.begin_offset;
      }
    }
  }
  in.close();
  if (truncated_tail) {
    std::error_code ec;
    std::filesystem::resize_file(native_path(path_), static_cast<std::uintmax_t>(truncate_at), ec);
    if (ec) { last_error_ = "JOURNAL_TAIL_TRUNCATE_ERROR"; return false; }
    if (!sync_file_to_stable_storage(path_)) {
      last_error_ = "JOURNAL_TAIL_SYNC_ERROR"; return false;
    }
  }
  return true;
}

JournalCommitResult EventJournal::commit(const std::string& tx, const std::string& idem,
                                          std::uint64_t expected,
                                          const std::vector<JournalEvent>& events) {
  std::lock_guard<std::mutex> lock(mutex_);
  if (!opened_) return {false, false, state_version_, "JOURNAL_NOT_OPEN"};
  if (tx.empty() || idem.empty() || events.empty()) return {false, false, state_version_, "TRANSACTION_INVALID"};
  const auto fingerprint = request_fingerprint(tx, expected, events);
  auto old = idempotency_.find(idem);
  if (old != idempotency_.end()) {
    if (old->second == fingerprint) return {true, true, state_version_, {}};
    return {false, false, state_version_, "IDEMPOTENCY_KEY_REUSED"};
  }
  if (transaction_ids_.count(tx)) return {false, false, state_version_, "TRANSACTION_ID_REUSED"};
  if (expected != state_version_) return {false, false, state_version_, "STATE_VERSION_CONFLICT"};
  if (state_version_ == std::numeric_limits<std::uint64_t>::max())
    return {false, false, state_version_, "STATE_VERSION_EXHAUSTED"};
  std::set<std::string> batch_ids;
  std::size_t added_payload_bytes = 0;
  std::size_t next_identity_bytes = identity_memory_bytes_;
  if (!add_identity_cost(next_identity_bytes, idem, fingerprint, next_identity_bytes) ||
      !add_identity_cost(next_identity_bytes, tx, fingerprint, next_identity_bytes))
    return {false, false, state_version_, "JOURNAL_RESOURCE_LIMIT_EXCEEDED"};
  for (const auto& event : events) {
    if (event.event_id.empty() || event.kind.empty() || event_ids_.count(event.event_id) ||
        batch_ids.count(event.event_id)) return {false, false, state_version_, "EVENT_ID_INVALID_OR_DUPLICATE"};
    if (event.payload.size() > std::numeric_limits<std::size_t>::max() - added_payload_bytes)
      return {false, false, state_version_, "JOURNAL_RESOURCE_LIMIT_EXCEEDED"};
    added_payload_bytes += event.payload.size();
    std::size_t next_bytes = 0;
    if (!add_identity_cost(next_identity_bytes, event.event_id, {}, next_bytes))
      return {false, false, state_version_, "JOURNAL_RESOURCE_LIMIT_EXCEEDED"};
    next_identity_bytes = next_bytes;
    batch_ids.insert(event.event_id);
  }
  if ((limits_.max_identity_bytes && next_identity_bytes > limits_.max_identity_bytes) ||
      (limits_.max_events && events.size() > limits_.max_events -
          std::min(limits_.max_events, events_.size())) ||
      (limits_.max_payload_bytes && added_payload_bytes > limits_.max_payload_bytes -
          std::min(limits_.max_payload_bytes, retained_payload_bytes_)) ||
      (limits_.max_transactions && transaction_ids_.size() >= limits_.max_transactions)) {
    return {false, false, state_version_, "JOURNAL_RESOURCE_LIMIT_EXCEEDED"};
  }
  if (!append_frame(begin_frame(tx, idem, expected, fingerprint), false)) {
    opened_ = false; return {false, false, state_version_, last_error_};
  }
  // Frames before COMMIT are ignored by recovery, so one barrier after the
  // last event is enough: it makes all of them durable before COMMIT is written.
  for (std::size_t i = 0; i < events.size(); ++i) {
    if (!append_frame(event_frame(tx, events[i]), i + 1 == events.size())) {
      opened_ = false; return {false, false, state_version_, last_error_};
    }
  }
  if (!append_frame(commit_frame(tx, expected + 1, events.size(), fingerprint))) {
    opened_ = false;
    if (last_error_ == "JOURNAL_INJECTED_SYNC_FAILURE" ||
        last_error_ == "JOURNAL_SYNC_GATE_EXCEPTION" ||
        last_error_ == "JOURNAL_SYNC_ERROR") {
      // The COMMIT frame may have reached the filesystem even though its
      // stable-storage barrier failed. Recovery plus idempotent retry resolves
      // whether the transaction committed.
      return {false, false, state_version_, "JOURNAL_COMMIT_OUTCOME_UNKNOWN"};
    }
    return {false, false, state_version_, last_error_};
  }
  const auto committed_version = state_version_ + 1;
  for (auto event : events) {
    event.state_version = committed_version;
    events_.push_back(std::move(event));
    event_ids_.insert(events_.back().event_id);
  }
  retained_payload_bytes_ += added_payload_bytes;
  identity_memory_bytes_ = next_identity_bytes;
  idempotency_[idem] = fingerprint;
  transaction_ids_[tx] = fingerprint;
  state_version_ = committed_version;
  return {true, false, state_version_, {}};
}
std::uint64_t EventJournal::state_version() const {
  std::lock_guard<std::mutex> lock(mutex_); return state_version_;
}
std::vector<JournalEvent> EventJournal::committed_events() const {
  std::lock_guard<std::mutex> lock(mutex_); return events_;
}
JournalTailResult EventJournal::committed_tail(
    std::uint64_t after_state_version, JournalTailLimits limits) const {
  std::lock_guard<std::mutex> lock(mutex_);
  JournalTailResult result;
  result.after_state_version = after_state_version;
  result.current_state_version = state_version_;
  if (!opened_) {
    result.error = "JOURNAL_TAIL_NOT_OPEN";
    return result;
  }
  if (after_state_version > state_version_) {
    result.error = "JOURNAL_TAIL_WATERMARK_AHEAD";
    return result;
  }
  if (after_state_version < checkpoint_base_state_version_) {
    result.error = "JOURNAL_TAIL_BEHIND_COMPACTION_BASE";
    return result;
  }
  if (after_state_version == state_version_) {
    result.ok = true;
    return result;
  }
  if (limits.max_events == 0 || limits.max_total_bytes == 0) {
    result.error = "JOURNAL_TAIL_LIMIT_INVALID";
    return result;
  }

  std::uint64_t expected_version = after_state_version + 1;
  bool saw_first_transaction = false;
  for (const auto& event : events_) {
    if (event.state_version <= after_state_version) continue;
    if ((!saw_first_transaction && event.state_version != expected_version) ||
        (saw_first_transaction && event.state_version < expected_version) ||
        (saw_first_transaction && event.state_version > expected_version &&
         (expected_version == std::numeric_limits<std::uint64_t>::max() ||
          event.state_version != expected_version + 1))) {
      result.events.clear();
      result.total_bytes = 0;
      result.error = "JOURNAL_TAIL_VERSION_GAP";
      return result;
    }
    if (saw_first_transaction && event.state_version > expected_version)
      ++expected_version;
    saw_first_transaction = true;
    if (result.events.size() >= limits.max_events) {
      result.events.clear();
      result.total_bytes = 0;
      result.error = "JOURNAL_TAIL_EVENT_LIMIT_EXCEEDED";
      return result;
    }
    const auto remaining = limits.max_total_bytes -
        std::min(limits.max_total_bytes, result.total_bytes);
    if (event.event_id.size() > remaining ||
        event.kind.size() > remaining - std::min(remaining, event.event_id.size()) ||
        event.payload.size() > remaining - std::min(remaining, event.event_id.size() + event.kind.size())) {
      result.events.clear();
      result.total_bytes = 0;
      result.error = "JOURNAL_TAIL_TOTAL_BYTES_LIMIT_EXCEEDED";
      return result;
    }
    result.total_bytes += event.event_id.size() + event.kind.size() + event.payload.size();
    result.events.push_back(event);
  }
  if (expected_version != state_version_ || result.events.empty()) {
    result.events.clear();
    result.total_bytes = 0;
    result.error = "JOURNAL_TAIL_VERSION_GAP";
    return result;
  }
  result.ok = true;
  return result;
}

bool EventJournal::compact_after_checkpoint(
    const std::string& snapshot_bytes, const std::string& expected_context_id,
    std::string* error) {
  std::lock_guard<std::mutex> lock(mutex_);
  if (!opened_) {
    if (error) *error = "JOURNAL_NOT_OPEN";
    return false;
  }
  SnapshotDocument document;
  if (!SnapshotCodec::inspect(snapshot_bytes, {}, &document, error))
    return false;
  if (document.context_id != expected_context_id ||
      document.state_version != state_version_ ||
      document.journal_sequence != state_version_) {
    if (error) *error = "JOURNAL_COMPACTION_SNAPSHOT_WATERMARK_MISMATCH";
    return false;
  }

  const auto digest = sha256_hex(snapshot_bytes);
  std::string header;
  if (!encode_checkpoint_header(state_version_, expected_context_id, digest,
          idempotency_, transaction_ids_, event_ids_, header)) {
    if (error) *error = "JOURNAL_COMPACTION_MANIFEST_LIMIT_EXCEEDED";
    return false;
  }

  const std::string temporary = path_ + ".compact.tmp";
  const std::string backup_temporary = path_ + ".bak.tmp";
  const std::string backup = path_ + ".bak";
  std::error_code ignored;
  std::filesystem::remove(native_path(temporary), ignored);
  std::filesystem::remove(native_path(backup_temporary), ignored);

  {
    std::ofstream out(native_path(temporary), std::ios::binary | std::ios::trunc);
    if (!out) {
      if (error) *error = "JOURNAL_COMPACTION_TEMP_OPEN_FAILED";
      return false;
    }
    out.write(kMagicV2, static_cast<std::streamsize>(sizeof(kMagicV2) - 1));
    put_u32(out, static_cast<std::uint32_t>(header.size()));
    out.write(header.data(), static_cast<std::streamsize>(header.size()));
    put_u32(out, crc32(header));
    out.flush();
    if (!out) {
      out.close();
      std::filesystem::remove(native_path(temporary), ignored);
      if (error) *error = "JOURNAL_COMPACTION_TEMP_WRITE_FAILED";
      return false;
    }
  }
  if (!sync_file_to_stable_storage(temporary)) {
    std::filesystem::remove(native_path(temporary), ignored);
    if (error) *error = "JOURNAL_COMPACTION_TEMP_SYNC_FAILED";
    return false;
  }

  if (!copy_file_durable(path_, backup_temporary)) {
    std::filesystem::remove(native_path(temporary), ignored);
    std::filesystem::remove(native_path(backup_temporary), ignored);
    if (error) *error = "JOURNAL_COMPACTION_BACKUP_COPY_FAILED";
    return false;
  }
  if (!atomic_replace_file(backup_temporary, backup) ||
      !sync_parent_directory(path_)) {
    std::filesystem::remove(native_path(temporary), ignored);
    std::filesystem::remove(native_path(backup_temporary), ignored);
    if (error) *error = "JOURNAL_COMPACTION_BACKUP_SYNC_FAILED";
    return false;
  }
  if (!atomic_replace_file(temporary, path_)) {
    std::filesystem::remove(native_path(temporary), ignored);
    if (error) *error = "JOURNAL_COMPACTION_REPLACE_FAILED";
    return false;
  }
  if (!sync_parent_directory(path_)) {
    opened_ = false;
    if (error) *error = "JOURNAL_COMPACTION_DIRECTORY_SYNC_FAILED";
    return false;  // New file may be installed; reopen and inspect its checkpoint.
  }

  events_.clear();
  retained_payload_bytes_ = 0;
  checkpoint_base_state_version_ = state_version_;
  checkpoint_context_id_ = expected_context_id;
  checkpoint_snapshot_digest_ = digest;
  compacted_ = true;
  append_frame_count_ = 0;
  last_error_.clear();
  if (error) error->clear();
  return true;
}

JournalCheckpointInfo EventJournal::checkpoint_info() const {
  std::lock_guard<std::mutex> lock(mutex_);
  JournalCheckpointInfo info;
  info.compacted = compacted_;
  info.base_state_version = checkpoint_base_state_version_;
  info.context_id = checkpoint_context_id_;
  info.snapshot_digest = checkpoint_snapshot_digest_;
  return info;
}

std::size_t EventJournal::identity_memory_bytes() const {
  std::lock_guard<std::mutex> lock(mutex_);
  return identity_memory_bytes_;
}

std::string EventJournal::last_error() const {
  std::lock_guard<std::mutex> lock(mutex_); return last_error_;
}
}  // namespace surge
