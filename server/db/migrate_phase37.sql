CREATE TABLE IF NOT EXISTS problem_sets (
    id INT AUTO_INCREMENT PRIMARY KEY,
    user_id INT NOT NULL,
    title VARCHAR(60) NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS problem_set_items (
    set_id INT NOT NULL,
    question_id INT NOT NULL,
    PRIMARY KEY (set_id, question_id),
    FOREIGN KEY (set_id) REFERENCES problem_sets(id) ON DELETE CASCADE,
    FOREIGN KEY (question_id) REFERENCES questions(id) ON DELETE CASCADE
);
