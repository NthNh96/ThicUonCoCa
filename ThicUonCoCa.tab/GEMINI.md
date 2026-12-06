---
description: Quy tắc ngôn ngữ giao tiếp tiếng Việt cho AI Agent
---

# Quy tắc Ngôn ngữ (Language Rules)

- **Giao tiếp & Giải thích:** Luôn phản hồi, trò chuyện và giải thích mọi vấn đề cho người dùng bằng **tiếng Việt** tự nhiên, ngắn gọn, dễ hiểu.
- **Tài liệu & Kế hoạch (Artifacts / Plans):** Viết toàn bộ kế hoạch triển khai, báo cáo phân tích và hướng dẫn cho người dùng bằng **tiếng Việt**.
- **Mã nguồn & Thuật ngữ kỹ thuật:** Giữ nguyên tên biến, tên hàm, câu lệnh CLI, thông báo lỗi gốc và các thuật ngữ chuyên ngành phổ biến (ví dụ: `commit`, `branch`, `API`, `endpoint`, `props`, `state`) để đảm bảo tính chính xác.

# Quy tắc Tạo File & Mã nguồn

- **Không ghi tác giả (`author` / `author(s)`):** Không bao giờ thêm trường `author`, `authors`, hay `author(s)` (như `Nam lele`) vào `bundle.yaml`, `extension.json`, comment đầu file, docstring hay bất kỳ file mới nào được tạo ra.

# Quy tắc Thiết kế Tool Dimension (Revit / pyRevit)

- **Khoảng cách giữa các lớp Dimension theo tỉ lệ View:** Luôn đặt mặc định khoảng cách giữa 2 lớp dim bằng **3.0 mm trên khổ giấy × tỉ lệ View** (`3.0 * view.Scale`), cụ thể: `300 mm` với tỉ lệ `1:100`, `600 mm` với tỉ lệ `1:200`, `150 mm` với tỉ lệ `1:50`, v.v.
