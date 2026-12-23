---
description: Quy tắc ngôn ngữ giao tiếp tiếng Việt cho AI Agent
---

# Quy tắc Ngôn ngữ (Language Rules)

- **Giao tiếp & Giải thích:** Luôn phản hồi, trò chuyện và giải thích mọi vấn đề cho người dùng bằng **tiếng Việt** tự nhiên, ngắn gọn, dễ hiểu.
- **Tài liệu & Kế hoạch (Artifacts / Plans):** Viết toàn bộ kế hoạch triển khai, báo cáo phân tích và hướng dẫn cho người dùng bằng **tiếng Việt**.
- **Mã nguồn & Thuật ngữ kỹ thuật:** Giữ nguyên tên biến, tên hàm, câu lệnh CLI, thông báo lỗi gốc và các thuật ngữ chuyên ngành phổ biến (ví dụ: `commit`, `branch`, `API`, `endpoint`, `props`, `state`) để đảm bảo tính chính xác.

# Quy tắc Phản hồi & Công cụ

- **Kết nối MCP:** Chỉ kết nối và sử dụng MCP khi người dùng yêu cầu.
- **Định dạng trả về code:** Chỉ trả về code hoàn chỉnh, không giải thích mở đầu/kết luận.

# Quy tắc Tạo File & Mã nguồn

- **Không ghi tác giả (`author` / `author(s)`):** Không bao giờ thêm trường `author`, `authors`, hay `author(s)` (như `Nam lele`) vào `bundle.yaml`, `extension.json`, comment đầu file, docstring hay bất kỳ file mới nào được tạo ra.

# Quy tắc Phiên bản Revit & API (Revit 2024.3.6)

- **Phiên bản mục tiêu mặc định:** Mọi tool pyRevit mới và chỉnh sửa từ nay về sau đều viết chuẩn cho **Revit 2024.3.6** (Revit API 2024, .NET Framework 4.8).
- **Quy chuẩn Revit 2024 API:**
  - **ElementId (64-bit):** Sử dụng `ElementId.Value` (`Int64`) thay cho `ElementId.IntegerValue` (đã deprecated từ Revit 2024). Khi khởi tạo `ElementId` từ số nguyên trên IronPython, ép kiểu `System.Int64` (ví dụ `ElementId(Int64(id_val))`) hoặc truyền trực tiếp `BuiltInCategory` / `BuiltInParameter`.
  - **Đơn vị & Tham số (`ForgeTypeId`):** Sử dụng `UnitTypeId`, `SpecTypeId`, `GroupTypeId` kết hợp `UnitUtils.ConvertFromInternalUnits` / `UnitUtils.ConvertToInternalUnits`. Không dùng các enum cũ đã loại bỏ/deprecated như `DisplayUnitType`, `ParameterType`, `BuiltInParameterGroup`.
  - **Topography:** Ưu tiên API `Toposolid` thay cho `TopographySurface` cũ khi làm việc với địa hình.
  - **Tương thích pyRevit:** Đảm bảo chạy ổn định trên engine mặc định của pyRevit (IronPython 2.7, mã hóa `# -*- coding: utf-8 -*-`, tương thích .NET Framework 4.8 & WPF/WinForms) hoặc CPython 3 khi có chỉ định `#! python3`.

# Quy tắc Thiết kế Tool Dimension (Revit / pyRevit)

- **Khoảng cách giữa các lớp Dimension theo tỉ lệ View:** Luôn đặt mặc định khoảng cách giữa 2 lớp dim bằng **3.0 mm trên khổ giấy × tỉ lệ View** (`3.0 * view.Scale`), cụ thể: `300 mm` với tỉ lệ `1:100`, `600 mm` với tỉ lệ `1:200`, `150 mm` với tỉ lệ `1:50`, v.v.

# Quy tắc Phối màu Icon cho Tool mới (pyRevit Ribbon)

- **Luôn tạo đủ cả 2 file `icon.png` (Light Theme) và `icon.dark.png` (Dark Theme)** kích thước chuẩn `96x96` px, nền trong suốt, phong cách flat vector sắc nét.
- **Tông màu chủ đạo (Phương án C — Hồng Cánh Sen tươi đậm chủ đạo + Xanh Ngọc Monstera & Mint tươi):**
  - **Light Mode (`icon.png`):**
    - Nét chính / điểm nhấn chủ đạo *(Dim, hatch, ký hiệu chính, nút badge)*: `#E11D74` (Hồng Cánh Sen tươi đậm)
    - Điểm nhấn hồng đậm *(chữ ký hiệu, tiêu đề phụ)*: `#B80D57` (hoặc `#177A66` Xanh Ngọc đậm khi cần tương phản mạnh trên khối hồng như nhóm Wall / List / Dim Line)
    - Khung cấu trúc / viền tường / khung bảng: `#1B6E5E` (Xanh Ngọc Monstera tươi; có thể dùng `#9E1452` Hồng Mận đậm nếu ưu tiên tương phản với ký hiệu xanh `#177A66`)
    - Điểm nhấn xanh phụ *(nét đứt, dấu `✓`, nút `+`, header phụ)*: `#26C48E` (Xanh Mint tươi)
    - Nền vùng fill rộng *(Area, Fill Region, Tag, Card, Viewport)*: `#FAD2E4` hoặc `#FCE3EE` (Hồng phấn trong sáng)
    - Nền lõi tường / khối phụ: `#F9B0D0` (Hồng dâu tươi)
    - Nét phụ / trục mờ: `#9C6882` · Ký hiệu trắng trên badge đậm: `#FFFFFF`
  - **Dark Mode (`icon.dark.png`):**
    - Nét chính / điểm nhấn chủ đạo: `#FF4791` (Hồng tươi rực) — nút badge chữ trắng dùng `#E11D74`
    - Điểm nhấn hồng sáng: `#FF85B8`
    - Khung cấu trúc sáng: `#FFD9EB` (hoặc `#FFC7E0`)
    - Điểm nhấn xanh Mint sáng: `#38E0A5` (hoặc `#34E0A1` / `#5CEBB6`)
    - Nền vùng fill / lõi tường tối: `#91174C` (alpha ~155–165) hoặc `#5C0E31` (nền solid tối); vùng mang ngữ nghĩa xanh dùng `#1B6E5E` (alpha ~175)
    - Nét phụ / trục mờ: `#D98DB0` · Ký hiệu trắng trên badge đậm: `#FFFFFF`
- **Không dùng màu lạc tông** (tránh xanh dương mặc định `#2563EB`, đỏ thuần `#EF4444`, cam `#F97316`, vàng `#F59E0B`, đen thuần `#000000`).
