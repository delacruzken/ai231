# Q&A Summary: BS Applied Intelligence, 7-Eleven Operations & Inventory

A quick reference guide covering the BS Applied Intelligence Curriculum, 7-Eleven branch operations, and store inventory management concepts.

---

## 📚 BS Applied Intelligence Program

### Program Overview

**Q: What is the BS Applied Intelligence program?**
A: A 152-unit, 4-year degree program designed to prepare students for careers in AI and intelligent systems. The program includes 51 courses spanning AI, Computer Science, Mathematics, General Education, Data Science, Physical Education, and Networking, culminating in a capstone project.

**Q: How many courses are in the program?**
A: The program includes 51 courses totaling 152 units across 8 course categories.

**Q: What are the major learning outcomes?**
A: Students develop competencies in:
- AI fundamentals and applications
- Software development and systems thinking
- Data analysis and machine learning
- Network infrastructure and security
- Professional communication and ethics
- Independent research and innovation

### Course Structure & Categories

**Q: What course categories does the program offer?**
A: 
- **AI (Artificial Intelligence)**: Core AI theory and algorithms
- **CS (Computer Science)**: Programming and software engineering
- **MT (Mathematics)**: Foundational and applied mathematics
- **GE (General Education)**: Communication, ethics, and liberal arts
- **DS (Data Science)**: Analytics, statistics, and big data
- **PE (Physical Education)**: Health and wellness
- **NT (Networking)**: Systems, infrastructure, and security
- **Capstone**: Industry-focused applied project

**Q: What is the capstone course?**
A: A culminating course where students apply their learning to solve a real-world problem or build a significant AI/systems project, often in collaboration with industry partners.

### Admission & Requirements

**Q: What are the admission requirements?**
A: Specific requirements are outlined in the program curriculum, typically including:
- High school diploma or equivalent
- Competitive entrance exam (if applicable)
- Minimum GPA or academic standing
- English language proficiency

**Q: What are the retention requirements?**
A: Students must maintain:
- Minimum GPA throughout the program
- Satisfactory progress in major courses
- Completion of prerequisite courses before advancing

**Q: What is required to graduate?**
A: Graduates must:
- Complete all 152 units across 51 courses
- Achieve minimum grades in core courses
- Successfully complete and present capstone project
- Meet all institutional and accreditation standards

### Career Paths

**Q: What careers can graduates pursue?**
A: Common career paths include:
- AI/ML Engineer or Researcher
- Software Developer or Architect
- Data Scientist or Analyst
- Systems Engineer or Network Administrator
- IT Consultant or Technology Manager
- Security Specialist
- Product Manager (Tech)

---

## 🏪 7-Eleven Philippines Operations

### Branch Overview

**Q: How many 7-Eleven branches are in the Philippines directory?**
A: The directory includes 88 fictional branches distributed across three major regions.

**Q: What regions are covered?**
A:
- **Luzon**: 48 branches (54.5%)
- **Visayas**: 26 branches (29.5%)
- **Mindanao**: 14 branches (16%)

**Q: What is the geographic distribution?**
A: Branches span multiple cities and provinces, each with unique store codes, assigned managers, and operational characteristics. The distribution reflects population centers and retail demand across the country.

### Store Operations

**Q: How many stores are in a typical 7-Eleven branch?**
A: The directory includes 24/7 store counts per branch, varying by location and market demand. Branches may operate 1 to multiple 24-hour stores.

**Q: What is the average staff per store?**
A: Average staffing levels are documented per branch, reflecting operational needs and store size. This typically ranges based on store volume and shift coverage requirements.

**Q: What information is tracked for each branch?**
A:
- Branch name and store codes
- City and region/province
- Branch manager name
- Number of 24/7 stores
- Average staff per store
- Contact and operational details

**Q: Who manages a 7-Eleven branch?**
A: Each branch has an assigned Branch Manager responsible for:
- Daily operations and staff supervision
- Store performance and compliance
- Customer service standards
- Inventory and supply chain coordination
- Regional strategy implementation

### Key Operational Metrics

**Q: What makes an effective branch?**
A: Success factors include:
- Proper staffing levels for peak hours
- Strong inventory management
- Consistent store cleanliness and presentation
- Customer satisfaction and service quality
- Sales performance vs. targets
- Staff training and retention

---

## 📦 Inventory Management Concepts

### Data Dictionary & Key Fields

**Q: What fields are tracked in the 7-Eleven Store Inventory System?**
A: The system tracks comprehensive inventory data including:

| Field | Purpose |
|-------|---------|
| **Item/SKU** | Unique product identifier |
| **Pricing** | Unit price and cost |
| **Margin %** | Profit margin percentage |
| **Shelf Qty** | Units available on sales floor |
| **Stockroom Qty** | Units in backroom storage |
| **Reorder Point** | Minimum inventory threshold |
| **Stock Value** | Total inventory value (qty × cost) |
| **Delivery Date** | Last/next shipment date |
| **Expiry Status** | Expiration date and freshness status |
| **Storage Type** | Cooler, shelf, freezer, etc. |
| **30-Day Sales** | Historical sales volume |
| **Days of Cover** | How many days current stock can support |

### Key Metrics & Best Practices

**Q: What is "Days of Cover"?**
A: The number of days the current inventory level can support at the current sales rate. Calculated as: (Total Stock Qty) ÷ (Average Daily Sales). A key metric for predicting stockouts.

**Q: How is Reorder Point determined?**
A: Reorder Point = (Lead Time in Days) × (Average Daily Sales) + Safety Stock
- Ensures adequate inventory during supplier lead time
- Prevents stockouts while minimizing overstock

**Q: What does Margin % indicate?**
A: The profit margin as a percentage of selling price:
Margin % = ((Selling Price - Cost) ÷ Selling Price) × 100
- Higher margin = better profitability per unit
- Must balance with sales volume and competitive positioning

**Q: Why is Expiry Status critical?**
A: Perishable goods (food, beverages, pharmacy) have expiration dates. The system tracks:
- Expiration date approach
- Stock rotation (FIFO - First In, First Out)
- Waste prevention
- Regulatory compliance
- Customer safety

**Q: How does Storage Type affect inventory management?**
A: Different product categories require specific storage:
- **Cooler**: Beverages, dairy, prepared foods
- **Freezer**: Frozen items, ice cream
- **Shelf**: Dry goods, packaged snacks, non-food items
- **Ambient**: Room temperature storage
- Proper storage maintains product quality and extends shelf life

### Operational Best Practices

**Q: What is the ideal inventory turnover strategy?**
A: Balance between:
1. **High Stock Levels**: Prevent stockouts, ensure availability
2. **Low Stock Levels**: Reduce waste, free up capital, minimize spoilage
3. **Optimal Strategy**: Maintain stock just above reorder point with safety buffer based on demand volatility

**Q: How should daily inventory decisions be made?**
A: Use data-driven approach:
- Monitor 30-Day Sales trends
- Calculate Days of Cover
- Compare current stock vs. Reorder Point
- Review Expiry Status regularly
- Adjust order quantities based on sales velocity
- Plan for seasonal demand changes

**Q: What prevents stockouts?**
A:
- Accurate Reorder Point setting
- Regular monitoring of stock levels
- Fast supplier response time (lead time)
- Safety stock buffer for demand spikes
- Sales forecasting and trend analysis
- Automated reorder triggers

**Q: How is waste minimized?**
A:
- FIFO rotation (Expiry Status awareness)
- Accurate demand forecasting (30-Day Sales)
- Proper storage conditions (Storage Type)
- Regular stock audits
- Markdown/promotion strategy for slow-moving items
- Coordination between branches for redistribution

**Q: What is Stock Value and why track it?**
A: Total inventory value = Shelf Qty + Stockroom Qty × Unit Cost
- Financial asset tracking
- Working capital management
- Identifies slow-moving, high-value items
- Helps optimize inventory investment
- Used in quarterly financial reporting

---

## 📋 Quick Reference

### For Students (BS Applied Intelligence)
- Browse course descriptions by category (AI, CS, MT, DS, NT, PE, GE)
- Review admission, retention, and graduation checklists
- Explore career path options and alumni outcomes
- Connect with advisors for program planning

### For 7-Eleven Operations
- Find branch information by region (Luzon, Visayas, Mindanao)
- Contact branch managers for operational queries
- Review branch performance metrics
- Coordinate inter-branch inventory transfers

### For Inventory Management
- Use Days of Cover to predict stockouts
- Set reorder points based on lead time and demand
- Track margin % for high-value product decisions
- Monitor expiry status for perishable items
- Analyze 30-day sales trends for forecasting

---

## 🔗 Related Resources

- **BS Applied Intelligence Program**: Program office, admissions team
- **7-Eleven Philippines**: Regional operations centers
- **Inventory System**: Point-of-sale (POS) system, supplier management interface

---

**Last Updated**: December 2024
**Document Set**: BS Applied Intelligence Curriculum v1.0 | 7-Eleven Branch Directory | 7-Eleven Inventory Management System
